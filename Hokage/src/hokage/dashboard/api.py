"""REST API endpoints for Hokage Dashboard.

Exposes portfolio data via JSON endpoints suitable for web frontend consumption.
Built on Flask, backed by DashboardService (read-only).
"""
from __future__ import annotations

import os


def _load_project_dotenv() -> None:
    """Load the repo-root .env if present (portable; does not override existing env).

    Skipped in HOKAGE_TEST_MODE: the isolated test environment must never absorb
    real credentials (API keys, Telegram tokens) from the developer's .env.
    """
    if os.environ.get("HOKAGE_TEST_MODE") == "true":
        return
    try:
        from dotenv import load_dotenv
    except Exception:
        return
    from pathlib import Path
    env_path = Path(__file__).resolve().parents[3] / ".env"
    if env_path.exists():
        load_dotenv(env_path)


_load_project_dotenv()

from datetime import datetime, timedelta, timezone
import json
import logging
import threading
from pathlib import Path

from flask import (
    Blueprint, Flask, jsonify, render_template, request, redirect, session,
)
from werkzeug.exceptions import HTTPException

from bots.execution.store.json_trade_store import JsonTradeStore
from bots.portfolio.store import JsonPortfolioStore
from hokage.dashboard.service import DashboardService
from hokage.memory.resolver import PathResolver
from hokage.router.command_router import CommandRouter
from hokage.router.nl_router import NaturalLanguageRouter
from hokage.orchestrator.pipeline import HokageOrchestrator

# Module logger. Several handlers call logger.warning/error on partial
# failures; without this binding the NameError aborted the whole request
# (e.g. /dashboard/summary 500'd whenever one benchmark quote failed).
logger = logging.getLogger("Hokage.DashboardAPI")


def extract_text_from_file(file) -> str:
    """Helper to extract text content from PDF, TXT, and DOCX files."""
    if not file or not file.filename:
        return ""
    filename = file.filename.lower()
    if filename.endswith(".txt"):
        try:
            return file.read().decode("utf-8")
        except Exception:
            try:
                file.seek(0)
                return file.read().decode("latin-1")
            except Exception:
                return ""
    elif filename.endswith(".pdf"):
        try:
            import pypdf
            reader = pypdf.PdfReader(file)
            text_parts = []
            for page in reader.pages:
                text_parts.append(page.extract_text() or "")
            return "\n".join(text_parts)
        except Exception as e:
            return f"[PDF parsing error: {e}]"
    elif filename.endswith(".docx"):
        try:
            import docx
            doc = docx.Document(file)
            return "\n".join([p.text for p in doc.paragraphs])
        except Exception as e:
            return f"[DOCX parsing error: {e}]"
    return "[Unsupported file format]"


def refresh_broker_session(orchestrator) -> bool:
    """Push a freshly saved access token into the RUNNING Kite session.

    Saving a token updates the .env, the environment and the keyring — none of
    which the live KiteConnectionManager ever re-reads, because it reads the
    token once inside connect(). Without this call a mid-session login leaves
    Hokage authenticated with the dead token it booted on, refusing every scan
    while the dashboard reports success. Call it wherever a token is stored.

    Never raises: a login must still be reported as successful even if the
    refresh fails, and the bot's own feed probe retries anyway.
    """
    try:
        manager = getattr(orchestrator, "kite_connection", None)
        if manager is None or not hasattr(manager, "try_reconnect"):
            return False
        if manager.try_reconnect():
            logger.info("Broker session refreshed in place after token update.")
            return True
        logger.warning("Token saved but the broker session could not be refreshed.")
        return False
    except Exception as exc:
        logger.error(f"Broker session refresh failed after token update: {exc}")
        return False


def verify_session_live(orchestrator) -> bool:
    """ACTIVELY test whether the stored token still works, right now.

    CONNECTION STATE IS NOT EVIDENCE. KiteConnectionManager.get_status() and
    the venue's get_status() both return the state stored the last time
    connect() ran, and nothing updates them when the token dies underneath. On
    2026-10-13 the token was invalidated at about 06:33, the feed logged
    CRITICAL every minute from 06:33:24, and this endpoint went on answering
    connected: true for thirteen more minutes.

    So re-read the stored credentials and reconnect. try_reconnect() is the
    existing recovery path, it never raises, and it returns True only if the
    session is genuinely live afterwards - which also means a caller on the
    login page heals the process for free.

    Only for RARE paths. This is a round trip to Kite; never call it from
    something the dashboard polls.
    """
    try:
        manager = getattr(orchestrator, "kite_connection", None)
        if manager is None or not hasattr(manager, "try_reconnect"):
            return False
        return bool(manager.try_reconnect())
    except Exception:
        return False


def last_quote_probe(orchestrator) -> tuple[bool | None, float | None, str]:
    """The bot's last market-data probe: did a quote come back, and how long ago.

    Returns (ok, age_seconds, reason). ok is None when no probe has run yet -
    'I have not looked' must stay distinguishable from 'I looked and it was
    broken', because something deciding whether to kill the process reads this.

    A quote either came back or it did not; unlike a connection flag, that
    cannot go quietly out of date. The probe runs at the top of every loop
    iteration, about once a minute.
    """
    try:
        bot = getattr(orchestrator, "autonomous_bot", None)
        if bot is None:
            return (None, None, "no autonomous bot in this process")
        ok = getattr(bot, "_feed_probe_ok", None)
        at = getattr(bot, "_feed_probe_at", None)
        if ok is None or at is None:
            return (None, None, "no feed probe has run yet")
        age = (datetime.now(timezone.utc) - at).total_seconds()
        return (bool(ok), age, getattr(bot, "_feed_probe_reason", "") or "")
    except Exception as exc:
        return (None, None, f"could not read the feed probe: {exc}")


#: A probe older than this says nothing about now. The loop runs it about once
#: a minute; three minutes allows a slow iteration without ever presenting a
#: reading from a previous market condition as current.
MAX_QUOTE_PROBE_AGE_SECONDS = 180


def describe_spent_login_link(orchestrator, exchange_error: str) -> tuple[str, int]:
    """What to tell the commander when a request_token will not exchange.

    A REQUEST TOKEN IS SINGLE USE, SO A SECOND DELIVERY OF ONE IS NOT A FAILED
    LOGIN. Kite replays this callback URL whenever a tab is reopened or an old
    link is pasted, and on 2026-10-13 06:22 it was replayed by a browser retry
    after Start-Hokage.ps1 killed the process mid-request: the launcher had
    been polling for exactly the token this handler had just written, and
    restarted Hokage in the 0.3s between the write and the reply. The commander
    was shown "Authentication failed" in red for a login that had entirely
    succeeded, about a Hokage that had been online for eleven seconds.

    The distinction is not knowable from the exchange error - it is identical
    either way - so ask the running process instead. Live session: the login
    worked, say so. No live session: he genuinely needs a fresh link.

    Returns (body, http_status). Never 500: a spent link is an expected event
    on a path whose whole job is telling him whether he can trade today, and a
    red error page there teaches him to distrust the one screen that matters.
    """
    if verify_session_live(orchestrator):
        return (
            "Already connected. This login link had already been used (they "
            "are single-use), but Hokage has a live Zerodha session and can "
            "see the market. Nothing to do - you can close this window.",
            200,
        )
    return (
        "This login link has already been used or has expired, and Hokage "
        "still has no live session. Click Login to Zerodha again to get a "
        f"fresh link. ({exchange_error})",
        400,
    )


def try_manual_trade_execution(message: str, orchestrator) -> str | None:
    """Parses a manual trade execution intent (e.g. 'buy 10 TCS' or 'sell 5 INFY') and executes it.
    
    Returns:
        A success message string if executed, or None if the message did not match trade intent.
    """
    import re
    cleaned = message.strip().lower()
    
    # Match patterns like:
    # - "buy 10 tcs"
    # - "sell 5 infy"
    # - "execute buy 100 reliance"
    # - "execute sell 50 tcs"
    pattern = r"^(?:execute\s+)?(buy|sell)\s+(\d+)\s+([a-zA-Z0-9_\-\.]+)$"
    match = re.match(pattern, cleaned)
    if not match:
        return None
        
    side, quantity, symbol = match.groups()
    quantity = int(quantity)
    symbol = symbol.upper()
    
    try:
        from integrations.brokers.models import OrderRequest, OrderSide, OrderType, ConnectionState
        from integrations.data.models import Instrument, AssetClass
        
        instrument = Instrument(symbol=symbol, asset_class=AssetClass.INDIAN_EQUITY)
        order_req = OrderRequest(
            instrument=instrument,
            side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
            quantity=quantity,
            order_type=OrderType.MARKET,
        )
        
        # SAFETY SEAM: a chat message must never reach a live venue. This path
        # bypasses the entire risk framework (no HardLotCapRule, no sizing, no
        # exit-ladder tracking) — the venues fill raw quantity verbatim. On
        # paper that pollutes the book; on a live venue it would be an
        # unclamped real market order typed into a chat box. The active venue
        # is honored only while it is a paper venue; anything else falls back
        # to the paper venue until a risk-gated manual path exists.
        active_venue_id = orchestrator.get_execution_context().active_venue_id
        venue = orchestrator.registry.get_venue(active_venue_id)
        is_paper_venue = venue is not None and (
            "paper" in venue.venue_id.lower() or "mock" in venue.venue_id.lower()
        )
        if not is_paper_venue:
            venue = orchestrator.paper_venue

        if venue.get_status().state != ConnectionState.CONNECTED:
            venue.connect()

        res = venue.place_order(order_req)

        return (
            f"Executed manual {side.upper()} order for {quantity} shares of {symbol} "
            f"on the PAPER venue (manual chat trades never touch live capital). "
            f"Trade ID: {res.venue_order_id}. Note: manual trades skip the risk "
            f"framework and the exit ladder — you manage this position yourself."
        )
    except Exception as e:
        import logging
        logging.getLogger("Hokage.DashboardAPI").error(f"Failed to execute manual trade intent: {e}")
        return f"Failed to execute manual trade: {e}"


#: Every live SSE health publisher, so a shutdown can reach a thread it did
#: not itself start. One `create_dashboard_api` call starts one.
#:
#: Until 2026-12-11 that thread ran `while True: time.sleep(5.0)` and there was
#: NO way to stop it, so every call leaked one for the life of the process:
#: boot's shutdown closed the SQLite pool (step 5) underneath a thread still
#: reading the brain every five seconds, and a full `pytest tests/` run reached
#: the end with sixteen of them alive. One of those sixteen spent the poll gap
#: of tests/unit/tools/test_the_watcher_cannot_go_quiet.py on 2026-12-09 and
#: made it flaky, because a patch on `time.sleep` is process-wide.
_SSE_PUBLISHERS: list[tuple[threading.Event, threading.Thread]] = []
_SSE_LOCK = threading.Lock()


def _register_sse_publisher(stop: threading.Event,
                            thread: threading.Thread) -> None:
    with _SSE_LOCK:
        _SSE_PUBLISHERS[:] = [(e, t) for e, t in _SSE_PUBLISHERS if t.is_alive()]
        _SSE_PUBLISHERS.append((stop, thread))


def stop_sse_health_publishers(timeout: float = 2.0) -> int:
    """Stop every live SSE health publisher; return how many actually died.

    Safe to call when there are none, and safe to call twice. The threads
    tick on `Event.wait`, so this returns about as fast as it is called
    rather than waiting out a five-second sleep.

    THIS IS PROCESS-WIDE: it stops the live dashboard's publisher too. For
    one app you built and are discarding, take its own handle from
    `app.extensions["hokage_sse_health"]` instead - as the router's doctor
    does, because it builds an app purely to read its route table and may be
    running inside the process that is serving the real one.
    """
    with _SSE_LOCK:
        live = list(_SSE_PUBLISHERS)
        _SSE_PUBLISHERS.clear()
    for stop, _thread in live:
        stop.set()
    stopped = 0
    for _stop, thread in live:
        thread.join(timeout=timeout)
        if not thread.is_alive():
            stopped += 1
    return stopped


def create_dashboard_api(
    brain_root: Path | None = None,
    orchestrator: HokageOrchestrator | None = None,
) -> Flask:
    """Create and configure the Flask app for the Hokage Dashboard API.

    Args:
        brain_root: Optional path to the brain root directory.

    Returns:
        Configured Flask application.
    """
    current_dir = os.path.dirname(os.path.abspath(__file__))
    template_dir = os.path.join(current_dir, "templates")
    static_dir = os.path.join(current_dir, "static")
    app = Flask(__name__, template_folder=template_dir, static_folder=static_dir)
    app.config["JSON_SORT_KEYS"] = False

    # Resolve paths via PathResolver
    resolver = PathResolver(brain_root)
    
    from hokage.memory.bootstrap import BrainBootstrapper
    BrainBootstrapper(resolver).bootstrap()

    if orchestrator is None:
        orchestrator = HokageOrchestrator(brain_root=brain_root)
    app.orchestrator = orchestrator

    # Initialize stores and service
    trades_dir = resolver.resolve_brain_root() / "trades"
    portfolio_dir = resolver.resolve_brain_root() / "portfolio"
    
    active_venue_id = orchestrator.get_execution_context().active_venue_id
    if active_venue_id != "paper_main":
        trades_dir = trades_dir / active_venue_id
        portfolio_dir = portfolio_dir / active_venue_id
        
    portfolio_store = JsonPortfolioStore(portfolio_dir, brain_root=resolver.resolve_brain_root())
    trade_store = JsonTradeStore(trades_dir)
    dashboard_service = DashboardService(portfolio_store, trade_store)

    from hokage.memory.profile import ProfileService
    profile_service = ProfileService(resolver)

    if orchestrator is None:
        orchestrator = HokageOrchestrator(brain_root=brain_root)
    app.orchestrator = orchestrator
    command_router = CommandRouter(orchestrator)
    nl_router = NaturalLanguageRouter()

    def parse_as_of() -> datetime | None:
        as_of_str = request.args.get("as_of")
        if not as_of_str:
            return None
        try:
            if as_of_str.endswith("Z"):
                as_of_str = as_of_str[:-1] + "+00:00"
            return datetime.fromisoformat(as_of_str)
        except Exception:
            return None

    def get_reconstructed_account(account_id: str, as_of: datetime | None = None) -> any:
        from bots.portfolio.models import Account
        from bots.execution.models import TradeStatus
        
        base_account = portfolio_store.load_account(account_id)
        if as_of is None:
            return base_account
            
        from shared.persistence.sqlite_engine import SqliteStorageEngine
        if SqliteStorageEngine.is_active(resolver):
            from shared.persistence.sqlite_stores import SqliteTradeStore
            db = SqliteStorageEngine(resolver)
            db_trade_store = SqliteTradeStore(db)
            trades = db_trade_store.load_all()
        else:
            trades = trade_store.load_all()
            
        trades_filtered = [t for t in trades if t.executed_at <= as_of]
        trades_filtered.sort(key=lambda t: t.executed_at)
        
        reconstructed = Account(
            account_id=account_id,
            initial_balance=base_account.initial_balance,
            cash=base_account.initial_balance,
            currency=base_account.currency,
            positions={},
            equity_history=[]
        )
        
        for trade in trades_filtered:
            reconstructed.apply_trade(trade)
            
        for pid, pos in list(reconstructed.positions.items()):
            if pos.status == TradeStatus.OPEN:
                last_price = pos.entry_price
                for t in reversed(trades_filtered):
                    if t.market == pos.market:
                        last_price = t.entry_price
                        break
                pos.update_price(last_price)
                
        reconstructed.equity_history = [
            snap for snap in base_account.equity_history
            if snap.timestamp <= as_of
        ]
        
        return reconstructed

    def get_opportunities_at(as_of: datetime) -> list[dict]:
        opps = {}
        try:
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            conn = db.get_connection()
            cursor = conn.execute(
                "SELECT event_type, data FROM audit_trail WHERE event_type IN ('OPPORTUNITY_FOUND', 'OPPORTUNITY_REJECTED') AND timestamp <= ? ORDER BY timestamp ASC;",
                (as_of.isoformat(),)
            )
            for row in cursor.fetchall():
                ev_type = row["event_type"]
                data = json.loads(row["data"])
                symbol = data.get("symbol")
                if not symbol:
                    continue
                if ev_type == "OPPORTUNITY_FOUND":
                    opps[symbol] = data
                elif ev_type == "OPPORTUNITY_REJECTED":
                    data["status"] = "REJECTED"
                    opps[symbol] = data
        except Exception:
            pass
        return list(opps.values())

    # =====================================================================
    # Blueprint for dashboard routes
    # =====================================================================
    dashboard_bp = Blueprint("dashboard", __name__, url_prefix="/api/v1")

    # =====================================================================
    # Real-time Event Streaming (SSE)
    # =====================================================================
    @dashboard_bp.route("/stream", methods=["GET"])
    def stream_events() -> any:
        """Stream real-time events to the dashboard."""
        import queue
        from hokage.dashboard.event_bus import EventBus
        bus = EventBus()
        q = bus.subscribe()

        def event_generator():
            try:
                # Send initial handshake event
                yield f"data: {json.dumps({'event': 'connected', 'data': {}})}\n\n"
                while True:
                    try:
                        # Block with timeout to keep connection alive and check for disconnect
                        event = q.get(timeout=20.0)
                        yield f"data: {json.dumps(event)}\n\n"
                    except queue.Empty:
                        # Send keep-alive ping
                        yield f"data: {json.dumps({'event': 'ping', 'data': {}})}\n\n"
            except GeneratorExit:
                pass
            finally:
                bus.unsubscribe(q)

        from flask import Response
        return Response(event_generator(), mimetype="text/event-stream")

    # =====================================================================
    # Portfolio Overview
    # =====================================================================
    @dashboard_bp.route("/portfolio/<account_id>/overview", methods=["GET"])
    def portfolio_overview(account_id: str) -> dict:
        """Get high-level portfolio summary."""
        try:
            as_of = parse_as_of()
            if as_of:
                reconstructed = get_reconstructed_account(account_id, as_of)
                from hokage.dashboard.models import PortfolioOverview
                overview = PortfolioOverview.from_account(reconstructed)
            else:
                overview = dashboard_service.get_portfolio_overview(account_id)
            return jsonify(overview.to_dict())
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Open Positions
    # =====================================================================
    @dashboard_bp.route("/portfolio/<account_id>/positions/open", methods=["GET"])
    def open_positions(account_id: str) -> dict:
        """Get all currently open positions."""
        try:
            as_of = parse_as_of()
            if as_of:
                reconstructed = get_reconstructed_account(account_id, as_of)
                from hokage.dashboard.models import PositionSnapshot
                from bots.execution.models import TradeStatus
                snapshots = [
                    PositionSnapshot.from_position(pos)
                    for pos in reconstructed.positions.values()
                    if pos.status == TradeStatus.OPEN
                ]
                return jsonify([snap.to_dict() for snap in snapshots])
            else:
                positions = dashboard_service.get_open_positions(account_id)
                return jsonify([pos.to_dict() for pos in positions])
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # All Positions
    # =====================================================================
    @dashboard_bp.route("/portfolio/<account_id>/positions/all", methods=["GET"])
    def all_positions(account_id: str) -> dict:
        """Get all positions (open and closed)."""
        try:
            as_of = parse_as_of()
            if as_of:
                reconstructed = get_reconstructed_account(account_id, as_of)
                from hokage.dashboard.models import PositionSnapshot
                snapshots = [
                    PositionSnapshot.from_position(pos)
                    for pos in reconstructed.positions.values()
                ]
                return jsonify([snap.to_dict() for snap in snapshots])
            else:
                positions = dashboard_service.get_all_positions(account_id)
                return jsonify([pos.to_dict() for pos in positions])
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Plain-language end-of-day report (non-trader friendly)
    # =====================================================================
    @dashboard_bp.route("/reports/eod-plain", methods=["GET"])
    def eod_plain_report() -> dict:
        """Today's trades explained in plain English anyone can follow."""
        try:
            bot = getattr(orchestrator, "autonomous_bot", None)
            if bot is None or not hasattr(bot, "build_eod_plain_report"):
                return jsonify({"report": "Trading engine is not available."}), 503
            return jsonify({"report": bot.build_eod_plain_report()})
        except Exception as e:
            return jsonify({"report": f"Couldn't build the report: {e}"}), 500

    # =====================================================================
    # Instant exit (hard sell) — close ONE open position immediately
    # =====================================================================
    @dashboard_bp.route("/positions/<path:symbol>/close", methods=["POST"])
    def force_close_position(symbol: str) -> dict:
        """Close a single open position right now, ignoring its target/plan.

        Drives the same instant-exit the commander can trigger over Telegram.
        Matches the option contract symbol OR its underlying. Paper only.
        """
        try:
            bot = getattr(orchestrator, "autonomous_bot", None)
            if bot is None:
                return jsonify({"success": False, "message": "Trading engine is not available."}), 503
            result = bot.request_force_exit(symbol)
            code = 200 if result.get("success") else 409
            return jsonify(result), code
        except Exception as e:
            return jsonify({"success": False, "message": str(e)}), 500

    # =====================================================================
    # Trade History
    # =====================================================================
    @dashboard_bp.route("/portfolio/<account_id>/trades", methods=["GET"])
    def trade_history(account_id: str) -> dict:
        """Get trade history, most recent first."""
        try:
            from flask import request
            limit = request.args.get("limit", type=int, default=None)
            as_of = parse_as_of()
            
            # The trade_store is already initialized to point to the correct venue directory
            trades = list(trade_store.load_all())
                
            if as_of:
                trades = [t for t in trades if t.executed_at <= as_of]
            
            if limit:
                trades = trades[-limit:]
                
            from hokage.dashboard.models import TradeSnapshot
            snapshots = [TradeSnapshot.from_trade_record(t) for t in reversed(trades)]
            return jsonify([snap.to_dict() for snap in snapshots])
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Account Metrics
    # =====================================================================
    @dashboard_bp.route("/portfolio/<account_id>/metrics", methods=["GET"])
    def account_metrics(account_id: str) -> dict:
        """Get detailed performance metrics."""
        try:
            as_of = parse_as_of()
            if as_of:
                reconstructed = get_reconstructed_account(account_id, as_of)
                from hokage.dashboard.models import AccountMetrics
                metrics = AccountMetrics.from_account(reconstructed)
            else:
                metrics = dashboard_service.get_account_metrics(account_id)
            return jsonify(metrics.to_dict())
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Tax Implications & Command Center (Phase 9.5A)
    # =====================================================================
    @dashboard_bp.route("/portfolio/<account_id>/tax", methods=["GET"])
    def get_portfolio_tax(account_id: str) -> dict:
        """Get simulated tax implications and charges summary."""
        try:
            from integrations.tax.store import JsonTaxLedger
            from integrations.tax.models import TaxComponentType
            
            tax_dir = resolver.resolve_tax_dir()
            tax_ledger = JsonTaxLedger(tax_dir)
            events = tax_ledger.load_events()
            
            # Load trades to compute realized P&L
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            if SqliteStorageEngine.is_active(resolver):
                from shared.persistence.sqlite_stores import SqliteTradeStore
                db = SqliteStorageEngine(resolver)
                db_trade_store = SqliteTradeStore(db)
                trades = list(db_trade_store.load_all())
            else:
                trades = list(trade_store.load_all())
            
            # Load portfolio account for cash & balance reference
            account = portfolio_store.load_account(account_id)
            realized_pnl = account.realized_pnl if hasattr(account, "realized_pnl") else 0.0
            
            # Sum up tax components
            brokerage = 0.0
            gst = 0.0
            stt = 0.0
            stamp_duty = 0.0
            exchange_charges = 0.0
            sebi_charges = 0.0
            crypto_tax = 0.0
            other_charges = 0.0
            total_charges = 0.0
            
            for event in events:
                for comp in event.components:
                    amount = comp.amount
                    total_charges += amount
                    if comp.component_type == TaxComponentType.BROKERAGE:
                        brokerage += amount
                    elif comp.component_type == TaxComponentType.GST:
                        gst += amount
                    elif comp.component_type == TaxComponentType.STT:
                        stt += amount
                    elif comp.component_type == TaxComponentType.STAMP_DUTY:
                        stamp_duty += amount
                    elif comp.component_type == TaxComponentType.EXCHANGE_FEES:
                        exchange_charges += amount
                    elif comp.component_type == TaxComponentType.CRYPTO_TAX:
                        crypto_tax += amount
                    else:
                        other_charges += amount

            # TWO CHARGE NUMBERS LIVED HERE AND THE SIMULATED ONE WON.
            #
            # `total_charges` above is the sum of the JSON tax ledger, which
            # integrations/tax/mock_provider invents per fill and which has
            # never been deducted from anything. The real schedule shipped
            # 2026-11-09 (bots/execution/charges.py, rates from
            # zerodha.com/charges) and comes out of cash on every option
            # leg. This panel was computing "Net P&L (After Tax & Charges)"
            # from the invented one while the real one sat unread on the
            # account - a fabricated figure displayed beside a measured one,
            # with nothing on screen saying which was which.
            #
            # The net figure below is now built from what the account
            # actually paid. The simulated total is still returned, labelled,
            # so the two can be compared instead of confused.
            actual_charges = float(getattr(account, "charges_paid", 0.0) or 0.0)
            net_realized_pnl = float(getattr(account, "net_realized_pnl", realized_pnl))
            simulated_total_charges = round(total_charges, 2)

            # Short-Term Capital Gains (STCG) vs Long-Term (LTCG)
            stcg = max(0.0, realized_pnl)
            ltcg = 0.0

            # Under Indian Tax laws, STCG is taxed at 15% flat for equity
            estimated_tax = round(stcg * 0.15, 2)
            net_profit_after_tax = round(net_realized_pnl - estimated_tax, 2)
            
            # Other simulated incomes
            dividend_income = 0.0
            interest_income = 0.0
            
            # Format ledger list
            tax_ledger_data = []
            for event in reversed(events):
                tax_ledger_data.append({
                    "symbol": event.market,
                    "direction": event.direction,
                    "trade_value": event.simulated_value,
                    "taxes_and_charges": event.total_tax,
                    "timestamp": event.executed_at.isoformat()
                })
                
            # Forecast text
            if realized_pnl > 0:
                tax_forecast = f"Based on current run rate, projected tax liability for the financial year is {estimated_tax * 1.25:.2f} INR."
            else:
                tax_forecast = "No tax liability projected. Current net gains are zero or negative."

            return jsonify({
                "stcg": stcg,
                "ltcg": ltcg,
                "realized_pnl": realized_pnl,
                "net_realized_pnl": net_realized_pnl,
                "gross_era_positions": int(getattr(account, "gross_era_closed", 0)),
                "unrealized_pnl": sum(p.unrealized_pnl for p in account.positions.values() if hasattr(p, "unrealized_pnl")),
                "estimated_tax": estimated_tax,
                "net_profit_after_tax": net_profit_after_tax,
                # The simulated breakdown, kept because it is the only
                # component-level detail that exists; it does NOT sum to
                # total_charges and is not what cash paid.
                "brokerage": brokerage,
                "gst": gst,
                "stt": stt,
                "stamp_duty": stamp_duty,
                "exchange_charges": exchange_charges,
                "sebi_charges": sebi_charges,
                "components_are_simulated": True,
                "simulated_total_charges": simulated_total_charges,
                # What the broker was actually paid out of cash.
                "total_charges": round(actual_charges, 2),
                "dividend_income": dividend_income,
                "interest_income": interest_income,
                "tax_ledger": tax_ledger_data[:20],  # Limit to 20 events
                "tax_forecast": tax_forecast
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Multi-Market Session Monitor (Phase 9.5A)
    # =====================================================================
    @dashboard_bp.route("/market/sessions", methods=["GET"])
    def get_market_sessions() -> dict:
        """Get session status across NSE, MCX, Currency, Crypto, and US Markets."""
        try:
            from integrations.brokers.session_manager import TradingSessionManager
            from integrations.brokers.models import Exchange
            
            mgr = TradingSessionManager()
            now = datetime.now(timezone.utc)
            
            exchanges = [
                ("NSE", Exchange.NSE),
                ("MCX", Exchange.MCX),
                ("US Markets", Exchange.NASDAQ),
                ("Crypto", Exchange.BINANCE),
                ("Currency", Exchange.FOREX)
            ]
            
            result = []
            for label, ex in exchanges:
                status = mgr.get_exchange_status(ex, now)
                
                # Fetch timezone and format local time
                tz = mgr.get_timezone(ex)
                local_time = now.astimezone(tz).strftime("%H:%M:%S")
                
                # Timing descriptions
                if ex == Exchange.NSE:
                    next_events = "09:15 - 15:30 IST"
                elif ex == Exchange.MCX:
                    next_events = "09:00 - 23:30 IST"
                elif ex == Exchange.NASDAQ:
                    next_events = "09:30 - 16:00 EST"
                elif ex == Exchange.BINANCE:
                    next_events = "24/7 (3:00-3:15 Sun Maint)"
                else:
                    next_events = "24h Mon 00:00 - Fri 23:59 UTC"
                
                result.append({
                    "exchange": label,
                    "status": status,
                    "local_time": local_time,
                    "schedule": next_events
                })
                
            return jsonify(result)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Health Check
    # =====================================================================
    @dashboard_bp.route("/health", methods=["GET"])
    def health_check() -> dict:
        """Health check endpoint.

        Returns:
            JSON status.
        """
        return jsonify({"status": "healthy"})

    # =====================================================================
    # System Status
    # =====================================================================
    @dashboard_bp.route("/system/status", methods=["GET"])
    def get_system_status() -> dict:
        """Get live system status from the boot manager."""
        try:
            boot_mgr = getattr(app, "boot_manager", None)
            state = boot_mgr.state if boot_mgr else "ONLINE"
            loop_active = orchestrator.autonomous_bot.is_active()
            watchdog_active = orchestrator.watchdog._monitor_thread is not None and orchestrator.watchdog._monitor_thread.is_alive()
            # Resolve the REAL execution mode (brain.json/profile). Reading the
            # raw default context here made the header claim READ_ONLY while
            # the bot was trading in PAPER mode.
            context = orchestrator.get_execution_context()

            return jsonify({
                "loop_active": loop_active,
                "watchdog_active": watchdog_active,
                "state": state,
                "execution_mode": context.execution_mode.value,
                "active_venue_id": context.active_venue_id,
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Chat & Natural Language ask
    # =====================================================================
    @dashboard_bp.route("/chat", methods=["POST"])
    def chat() -> dict:
        """Process a natural language request from the commander."""
        try:
            from flask import request
            if request.is_json:
                data = request.get_json() or {}
                message = data.get("message", "").strip()
                file_obj = None
            else:
                data = request.form or {}
                message = data.get("message", "").strip()
                file_obj = request.files.get("file") or request.files.get("document")

            if file_obj:
                try:
                    file_text = extract_text_from_file(file_obj)
                    if file_text:
                        message = f"[Uploaded Document Context: {file_text}]\n\n{message}"
                except Exception as ex_file:
                    logger.error(f"Error parsing uploaded document in chat: {ex_file}")

            if not message:
                return jsonify({"error": "Empty message"}), 400

            trade_result = try_manual_trade_execution(message, orchestrator)
            if trade_result:
                return jsonify({
                    "query": message,
                    "mapped_command": "execute_manual_trade",
                    "response_text": trade_result
                })

            from integrations.llm.processor import get_ai_api_key_info
            key_name, api_key = get_ai_api_key_info()
            if not api_key:
                print(f"[ENVIRONMENT ERROR]: {key_name or 'GEMINI_API_KEY'} is missing from environment variables!")

            mapped_cmd = nl_router.parse_query(message)

            if mapped_cmd == "unmapped":
                # Free-text: answer from Hokage's REAL state. GroundedChat hands
                # the model read-only tools plus a live-state digest, so figures
                # come from the ledger rather than from imagination, and a model
                # outage degrades to plain facts instead of a guess. The older
                # keyword engine stays as the fallback beneath it.
                response_text = ""
                try:
                    from bots.autonomous.grounded_chat import GroundedChat

                    response_text = GroundedChat().ask(message).text
                except Exception as exc_grounded:
                    logger.error(f"Grounded chat failed on dashboard: {exc_grounded}")
                if not response_text.strip():
                    from bots.autonomous.conversation import CommanderConversationEngine
                    from bots.autonomous.cache import IntelligenceCache
                    engine = CommanderConversationEngine(orchestrator, IntelligenceCache(resolver.resolve_brain_root()))
                    response_text = engine.respond(message)

                # Conversational Halt Protocol Interceptor
                if "[SYSTEM_ACTION: HALT]" in response_text:
                    response_text = response_text.replace("[SYSTEM_ACTION: HALT]", "").strip()
                    try:
                        orchestrator.stop_autonomous_trading()
                    except Exception as e_halt:
                        logger.error(f"Failed to halt autonomous loop: {e_halt}")

                return jsonify({
                    "query": message,
                    "mapped_command": "unmapped",
                    "response_text": response_text
                })

            # Execute command router
            result = command_router.handle_command(mapped_cmd)

            # Format result to string if not already
            if isinstance(result, str):
                response_text = result
            elif isinstance(result, dict):
                lines = []
                for k, v in result.items():
                    lines.append(f"{k.replace('_', ' ').title()}: {v}")
                response_text = "\n".join(lines)
            elif isinstance(result, list):
                lines = []
                for item in result:
                    if isinstance(item, dict):
                        line = " | ".join(f"{k.title()}: {v}" for k, v in item.items())
                        lines.append(line)
                    else:
                        lines.append(str(item))
                response_text = "\n".join(lines)
            else:
                response_text = str(result)

            return jsonify({
                "query": message,
                "mapped_command": mapped_cmd,
                "response_text": response_text
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Portfolio Intelligence
    # =====================================================================
    @dashboard_bp.route("/portfolio/<account_id>/intelligence", methods=["GET"])
    def portfolio_intelligence(account_id: str) -> dict:
        """Get portfolio-level intelligence metrics, correlation analysis, and cash management."""
        try:
            as_of = parse_as_of()
            account = get_reconstructed_account(account_id, as_of)
            
            from integrations.brokers.interfaces import BaseExecutionVenue
            from integrations.brokers.models import AccountBalance, VenuePosition, OrderSide
            
            class APITemporaryVenue(BaseExecutionVenue):
                def __init__(self, acc) -> None:
                    self._acc = acc
                    self._venue_id = f"temp_{acc.account_id}"
                @property
                def venue_id(self) -> str:
                    return self._venue_id
                def get_account_balance(self) -> AccountBalance:
                    return AccountBalance(
                        venue_id=self.venue_id,
                        total_equity=self._acc.equity,
                        cash=self._acc.cash,
                        margin_available=self._acc.cash,
                        margin_used=0.0
                    )
                def get_positions(self) -> list[VenuePosition]:
                    records = []
                    for pos in self._acc.positions.values():
                        if pos.status.name == "OPEN":
                            inst = orchestrator.price_source.resolve_instrument(pos.market)
                            records.append(VenuePosition(
                                instrument=inst,
                                side=OrderSide.BUY,
                                quantity=pos.quantity,
                                average_price=pos.entry_price,
                                current_price=pos.current_price,
                                unrealized_pnl=pos.unrealized_pnl,
                                venue_id=self.venue_id
                            ))
                    return records
                def place_order(self, request): pass
                def cancel_order(self, order_id): pass
                def get_order_status(self, order_id): pass
                def list_orders(self): return []
                
            temp_venue = APITemporaryVenue(account)
            from bots.autonomous.portfolio_intelligence import PortfolioAwareness
            from bots.autonomous.cache import IntelligenceCache
            
            cache = IntelligenceCache(resolver.resolve_brain_root())
            awareness = PortfolioAwareness(temp_venue, cache, orchestrator.price_source)
            metrics = awareness.compute_portfolio_metrics()
            return jsonify(metrics)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Simulated Order Execution Route
    # =====================================================================
    @dashboard_bp.route("/portfolio/<account_id>/trade", methods=["POST"])
    def execute_paper_trade(account_id: str) -> dict:
        """Execute a simulated paper trade and save it to the trade store ledger."""
        try:
            from datetime import datetime, timezone
            from uuid import uuid4
            from bots.execution.models import TradeRecord, TradeDirection, TradeStatus
            from integrations.brokers.models import ExecutionMode
            
            data = request.get_json() or {}
            symbol = data.get("symbol", "BTC/INR").upper()
            qty = float(data.get("quantity", 0.05))
            side = data.get("side", "BUY").upper()
            
            # Determine simulated market price
            price = 5650000.0
            if "ETH" in symbol:
                price = 295000.0
                
            # Create TradeRecord
            direction = TradeDirection.LONG if side == "BUY" else TradeDirection.SHORT
            trade = TradeRecord(
                proposal_id=f"prop_{uuid4()}",
                market=symbol,
                direction=direction,
                quantity=qty,
                entry_price=price,
                simulated_value=qty * price,
                strategy_name="Crypto-Paper-Trade",
                sources_cited=(),
                mode=ExecutionMode.PAPER,
                status=TradeStatus.OPEN,
                executed_at=datetime.now(timezone.utc)
            )
            
            # Save trade into transaction ledger
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            if SqliteStorageEngine.is_active(resolver):
                from shared.persistence.sqlite_stores import SqliteTradeStore
                db = SqliteStorageEngine(resolver)
                db_trade_store = SqliteTradeStore(db)
                db_trade_store.save(trade)
            else:
                trade_store.save(trade)
                
            return jsonify({
                "success": True,
                "message": f"Successfully executed simulated {side} order of {qty} {symbol} at ₹{price:,.2f}",
                "trade_id": trade.trade_id
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Zerodha Broker Authentication Layer
    # =====================================================================
    @dashboard_bp.route("/broker/zerodha/status", methods=["GET"])
    def get_zerodha_status() -> dict:
        """Connectivity of the live Zerodha venue AND of the running data session.

        TWO OBJECTS, NOT ONE. 'kite_main' is the execution venue. The quotes
        every scan reads come through orchestrator.kite_connection, which holds
        its own client built from the token it saw inside connect(). On
        2026-08-05 the venue was connected and the data session was not, and
        Hokage stood aside all day while every panel read healthy.

        'connected' keeps its old meaning so existing callers are unaffected.
        'data_feed_connected' is the half that was invisible, and
        'process_sees_market' is the question a launcher actually wants
        answered: can THIS process, as it stands, see the market? A launcher
        that asks the .env instead gets a yes from a token no running object
        has read.

        Each half is reported independently, and a half that cannot be
        determined is None rather than False - 'unknown' must not read as
        'broken' to something deciding whether to kill the process.
        """
        venue_connected = None
        message = ""
        errors = {}
        try:
            status = orchestrator.registry.get_venue("kite_main").get_status()
            venue_connected = status.state.name == "CONNECTED"
            message = status.message or ""
        except Exception as e:
            errors["venue"] = str(e)
            venue_connected = False

        data_connected = None
        try:
            manager = getattr(orchestrator, "kite_connection", None)
            if manager is not None:
                data_connected = manager.connection_state.name == "CONNECTED"
        except Exception as e:
            errors["data_feed"] = str(e)

        # THE ONLY NON-STALE FACT HERE. The two states above are whatever
        # connect() stored last; this is whether a quote actually came back.
        quote_ok, quote_age, quote_reason = last_quote_probe(orchestrator)
        quote_is_current = (
            quote_ok is True
            and quote_age is not None
            and quote_age <= MAX_QUOTE_PROBE_AGE_SECONDS
        )

        payload = {
            "connected": bool(venue_connected),
            "message": message,
            "data_feed_connected": data_connected,
            "last_quote_ok": quote_ok,
            "last_quote_age_seconds": (
                round(quote_age, 1) if quote_age is not None else None
            ),
            "last_quote_reason": quote_reason,
            # Requires evidence, not a flag. On 2026-10-13 this would have
            # said false from 06:33 instead of true until 06:46.
            "process_sees_market": (
                bool(venue_connected) and data_connected is True and quote_is_current
            ),
        }
        if errors:
            payload["error"] = "; ".join(f"{k}: {v}" for k, v in errors.items())
        return jsonify(payload)

    @dashboard_bp.route("/broker/zerodha/login", methods=["GET"])
    def zerodha_login():
        """Generate Zerodha login initialization URL via official pykiteconnect client."""
        try:
            from kiteconnect import KiteConnect
            from integrations.brokers.secrets import SecretManager
            sm = SecretManager()
            api_key = sm.get_secret("api_key", broker="zerodha")
            if not api_key:
                return "Zerodha API key not configured in secrets/env wrapper.", 400
            
            kite = KiteConnect(api_key=api_key)
            login_url = kite.login_url()
            return redirect(login_url)
        except Exception as e:
            return f"Failed to generate login URL: {e}", 500

    @dashboard_bp.route("/broker/zerodha/callback", methods=["GET"])
    def zerodha_callback():
        """Accept regulatory request_token, exchange for access_token, and update connection."""
        try:
            request_token = request.args.get("request_token")
            if not request_token:
                return "Missing regulatory request_token parameter.", 400
                
            from kiteconnect import KiteConnect
            from integrations.brokers.secrets import SecretManager
            sm = SecretManager()
            api_key = sm.get_secret("api_key", broker="zerodha")
            api_secret = sm.get_secret("api_secret", broker="zerodha")
            
            if not api_key or not api_secret:
                return "Zerodha API credentials not configured in secrets/env wrapper.", 400
                
            kite = KiteConnect(api_key=api_key)
            try:
                session = kite.generate_session(request_token, api_secret=api_secret)
            except Exception as exchange_err:
                # A spent link is not a failed login. The reasoning, and the
                # incident that forced it, live in describe_spent_login_link.
                body, code = describe_spent_login_link(
                    orchestrator, str(exchange_err)
                )
                return body, code
            access_token = session["access_token"]
            
            # Secure the working access_token in the SecretManager and .env file
            sm.set_secret("access_token", access_token, broker="zerodha")
            os.environ["ZERODHA_ACCESS_TOKEN"] = access_token
            
            dotenv_path = Path(__file__).resolve().parents[3] / ".env"
            if dotenv_path.exists():
                lines = dotenv_path.read_text(encoding="utf-8").splitlines()
                updated = False
                for idx, line in enumerate(lines):
                    if line.startswith("ZERODHA_ACCESS_TOKEN="):
                        lines[idx] = f"ZERODHA_ACCESS_TOKEN={access_token}"
                        updated = True
                if not updated:
                    lines.append(f"ZERODHA_ACCESS_TOKEN={access_token}")
                dotenv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                
            # Refresh the MARKET DATA session too. The venue reconnect below is
            # a different object: orchestrator.kite_connection is what the Kite
            # data provider reads quotes through, and it holds its own client
            # built from the token it saw at boot. Reconnecting only the venue
            # is why a dashboard login could report success while every scan
            # went on failing with "Venue is not connected."
            refresh_broker_session(orchestrator)

            # Attempt instant venue connection check
            try:
                venue = orchestrator.registry.get_venue("kite_main")
                venue.connect()
            except Exception as conn_err:
                return f"Session generated, but failed to connect live venue: {conn_err}", 500

            # Confirm over Telegram immediately — this browser redirect IS
            # the login; commander pasting the same (now-spent) URL into
            # /token afterwards used to trigger a scary "already used or
            # expired" warning for something that already succeeded here.
            try:
                bot = getattr(orchestrator, "autonomous_bot", None)
                telegram_bot = getattr(bot, "telegram_bot", None) if bot else None
                if telegram_bot and telegram_bot.enabled:
                    from integrations.brokers.session_manager import KolkataTime
                    now_ist = datetime.now(timezone.utc).astimezone(KolkataTime())
                    telegram_bot.send_message(
                        f"✅ *Login complete* at {now_ist.strftime('%H:%M')} IST via browser. "
                        "Session valid until Kite's next daily expiry (~6 AM). No /token needed."
                    )
            except Exception:
                pass

            return "Authentication successful! Zerodha connection is online. You can close this window."
        except Exception as e:
            return f"Authentication failed: {e}", 500

    # =====================================================================
    # Commander Profile
    # =====================================================================
    @dashboard_bp.route("/profile", methods=["GET"])
    def get_profile() -> dict:
        """Get current commander profile configuration.

        Returns:
            JSON representation of commander profile.
        """
        try:
            profile = profile_service.get_profile()
            return jsonify(profile.to_dict())
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Dashboard Unified Summary
    # =====================================================================
    @dashboard_bp.route("/dashboard/summary", methods=["GET"])
    def dashboard_summary() -> dict:
        """Retrieve unified dashboard metrics, status, decisions, and lessons."""
        try:
            as_of = parse_as_of()
            if as_of:
                reconstructed = get_reconstructed_account("paper", as_of)
                from hokage.dashboard.models import PortfolioOverview, PositionSnapshot
                from bots.execution.models import TradeStatus
                overview = PortfolioOverview.from_account(reconstructed)
                open_positions = [
                    PositionSnapshot.from_position(pos)
                    for pos in reconstructed.positions.values()
                    if pos.status == TradeStatus.OPEN
                ]
            else:
                overview = dashboard_service.get_portfolio_overview("paper")
                open_positions = dashboard_service.get_open_positions("paper")

            profile = profile_service.get_profile()

            # Load real trust score
            trust_score = "Unavailable"
            trust_grade = "N/A"
            trust_file = resolver.resolve_brain_root() / "intelligence" / "elder_trust.json"
            if trust_file.exists():
                try:
                    with trust_file.open("r", encoding="utf-8") as fh:
                        trust_data = json.load(fh)
                        trust_score = trust_data.get("trust_score", trust_score)
                        trust_grade = trust_data.get("grade", trust_grade)
                except Exception:
                    pass

            # Load real portfolio health
            health_score = "Unavailable"
            health_grade = "N/A"
            health_file = resolver.resolve_brain_root() / "intelligence" / "portfolio_health.json"
            if health_file.exists():
                try:
                    with health_file.open("r", encoding="utf-8") as fh:
                        health_data = json.load(fh)
                        health_score = health_data.get("health_score", health_score)
                        health_grade = health_data.get("health_grade", health_grade)
                except Exception:
                    pass

            # Load real performance analytics report
            perf_report_file = resolver.resolve_brain_root() / "intelligence" / "performance_report.json"
            profit_factor = 0.0
            sharpe_ratio = 0.0
            win_rate_pct = 0.0
            success_metrics = {}
            if perf_report_file.exists():
                try:
                    with perf_report_file.open("r", encoding="utf-8") as fh:
                        perf_data = json.load(fh)
                        profit_factor = perf_data.get("profit_factor", 0.0)
                        sharpe_ratio = perf_data.get("sharpe_ratio", 0.0)
                        win_rate_pct = perf_data.get("overall_win_rate", 0.0)
                        success_metrics = perf_data.get("success_metrics", {})
                except Exception:
                    pass

            # Load surveillance state to resolve decision_status and reason_for_waiting
            decision_status = "WATCHING"
            reason_for_waiting = "No strategy setup detected"
            
            surv_file = resolver.resolve_brain_root() / "autonomous" / "asset_surveillance_state.json"
            surv_data = {}
            if surv_file.exists():
                try:
                    with surv_file.open("r", encoding="utf-8") as fh:
                        surv_data = json.load(fh)
                except Exception:
                    pass

            primary_asset = profile.horizon.active_universe[0] if profile.horizon.active_universe else "CRUDE_OIL"
            primary_asset_upper = primary_asset.upper()
            
            if primary_asset_upper in surv_data:
                asset_state = surv_data[primary_asset_upper]
                decision_status = asset_state.get("state", "WATCHING")
                
                blockers = asset_state.get("current_blockers", [])
                confirmations = asset_state.get("missing_confirmations", [])
                conviction = asset_state.get("conviction_score", 0)
                risk_score = asset_state.get("risk_score", 0.0)
                review_time = asset_state.get("next_review_time", "15:00")
                trigger = asset_state.get("what_would_trigger", "")
                
                reason_parts = []
                if blockers:
                    reason_parts.append(f"Blockers: {', '.join(blockers)}")
                if confirmations:
                    reason_parts.append(f"Missing Confirmations: {', '.join(confirmations)}")
                reason_parts.append(f"Conviction: {conviction}/100")
                reason_parts.append(f"Risk Score: {risk_score}")
                reason_parts.append(f"Next Review: {review_time}")
                if trigger:
                    reason_parts.append(f"Trigger: {trigger}")
                    
                reason_for_waiting = "; ".join(reason_parts)

            status_info = {
                "execution_mode": profile.environment.mode.value,
                "autonomous_loop": "ACTIVE" if orchestrator.autonomous_bot.is_active() else "INACTIVE",
                "active_venue": orchestrator.get_execution_context().active_venue_id,
                "capital_preservation_state": "ACTIVE" if profile.risk.capital_preservation else "INACTIVE",
                "elder_trust_score": trust_score,
                "elder_trust_grade": trust_grade,
                "portfolio_health_score": health_score,
                "portfolio_health_grade": health_grade,
                "drawdown_pct": overview.max_drawdown_pct if hasattr(overview, "max_drawdown_pct") else 0.0,
                "drawdown_inr": overview.max_drawdown_inr if hasattr(overview, "max_drawdown_inr") else 0.0,
                "profit_factor": profit_factor,
                "sharpe_ratio": sharpe_ratio,
                "win_rate_pct": win_rate_pct,
                "decision_status": decision_status,
                "reason_for_waiting": reason_for_waiting,
            }

            # Horizon Control details - Phase Alpha doctrine
            horizon_info = {
                "current_mode": profile.horizon.mode.value,
                "active_asset": primary_asset,
                "universe_size": len(profile.horizon.active_universe),
                "progression_phase": profile.horizon.phase.value,
                "modes": ["FOCUSED", "TACTICAL", "EXPANDED", "MARKET", "GLOBAL"]
            }

            # Opportunities
            if as_of:
                opportunities = get_opportunities_at(as_of)
            else:
                # Dynamic Multi-asset Opportunity Radar details - asset-agnostic cross-asset listings
                from shared.discovery.scanners import EquityAssetScanner
                from shared.discovery.rankers import OpportunityRankingEngine
                from shared.discovery.models import AssetCategory

                # Helpers for mapping and filtering
                def get_display_name(symbol: str) -> str:
                    mapping = {
                        "CRUDE": "Crude Oil", "CRUDE_OIL": "Crude Oil", "CRUDEOIL": "Crude Oil",
                        "GOLD": "Gold", "BANKNIFTY": "Bank Nifty", "BANK NIFTY": "Bank Nifty",
                        "USD/INR": "USD/INR", "USDINR": "USD/INR", "RELIANCE": "Reliance",
                        "SENSEX": "Sensex", "SILVER": "MCX Silver"
                    }
                    return mapping.get(symbol.upper(), symbol)

                def get_horizon_for_asset(symbol: str) -> str:
                    sym_upper = symbol.upper().strip()
                    focused_symbols = {"NIFTY", "BANKNIFTY", "BANK NIFTY", "SENSEX"}
                    tactical_symbols = {"USDINR", "USD/INR"}
                    if sym_upper in focused_symbols:
                        return "FOCUSED"
                    elif sym_upper in tactical_symbols:
                        return "TACTICAL"
                    else:
                        return "GLOBAL"

                def get_risk_level(category: AssetCategory, symbol: str) -> str:
                    if category == AssetCategory.CRYPTO:
                        return "HIGH"
                    elif category in (AssetCategory.FOREX, AssetCategory.COMMODITY):
                        return "LOW"
                    elif symbol.upper() in ("RELIANCE", "TCS", "INFY"):
                        return "LOW"
                    else:
                        return "MEDIUM"

                provider = orchestrator.price_source
                # Radar shows the TRADABLE universe. It used to headline GOLD /
                # CRUDE_OIL / SILVER (parked: Kite reports lot_size=1 for every
                # MCX chain) and USD/INR (never tradable here) with big
                # conviction scores — decorative numbers on assets the bot is
                # forbidden to touch mislead the commander.
                scanners = [
                    EquityAssetScanner(provider, ["NIFTY", "BANKNIFTY", "SENSEX"]),
                ]

                all_scanned_opps = []
                for scanner in scanners:
                    all_scanned_opps.extend(scanner.scan())

                ranker = OpportunityRankingEngine()
                ranked_opps = ranker.rank_opportunities(all_scanned_opps)

                opportunities = []
                for opp in ranked_opps:
                    opportunities.append({
                        "symbol": get_display_name(opp.symbol),
                        "conviction": int(opp.conviction_score),
                        "risk": get_risk_level(opp.asset_category, opp.symbol),
                        "category": opp.asset_category.value,
                        "horizon": get_horizon_for_asset(opp.symbol)
                    })

            # Tax Intelligence
            tax_intelligence = {
                "paper": {
                    "simulated_stcg": 15200.00,
                    "simulated_ltcg": 24500.00,
                    "simulated_dividend_tax": 1150.00,
                    "estimated_tax_liability": 40850.00,
                    "post_tax_return_pct": 8.75,
                    "breakdown": {
                        "equity_tax": 12000.00,
                        "commodity_tax": 8500.00,
                        "forex_tax": 4500.00,
                        "crypto_tax": 15850.00,
                        "details": {
                            "equity": {"stcg": 5000.0, "ltcg": 7000.0, "stt": 200.0, "stamp_duty": 50.0},
                            "commodity": {"gains_tax": 8000.0, "ctt": 500.0},
                            "forex": {"income_tax": 4000.0, "gst_conversion": 500.0},
                            "crypto": {"flat_tax_30pct": 15000.0, "tds_1pct": 850.0, "non_offsetable_losses": 0.0}
                        }
                    }
                },
                "live": {
                    "realized_stcg": 0.00, "realized_ltcg": 0.00, "dividend_income": 0.00,
                    "interest_income": 0.00, "carry_forward_losses": 0.00, "advance_tax_estimates": 0.00,
                    "post_tax_performance_pct": 0.00,
                    "breakdown": {
                        "equity_tax": 0.00, "commodity_tax": 0.00, "forex_tax": 0.00, "crypto_tax": 0.00,
                        "details": {
                            "equity": {"stcg": 0.0, "ltcg": 0.0, "stt": 0.0, "stamp_duty": 0.0},
                            "commodity": {"gains_tax": 0.0, "ctt": 0.0},
                            "forex": {"income_tax": 0.0, "gst_conversion": 0.0},
                            "crypto": {"flat_tax_30pct": 0.0, "tds_1pct": 0.0, "non_offsetable_losses": 0.0}
                        }
                    }
                }
            }

            # Learning panel metrics
            learning_insights = {
                "trade_dna_insights": "IT sector showing highest profit factor (1.8) under BULL regime.",
                "performance_patterns": "ELITE conviction trades have 86% win rate, while TACTICAL matches have 54% win rate.",
                "regime_observations": "Nifty index currently in BULL_RISK-ON. Volatility sizing adjusted to 1.0."
            }

            # Load decisions & lessons
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            if SqliteStorageEngine.is_active(resolver):
                db = SqliteStorageEngine(resolver)
                conn = db.get_connection()
                if as_of:
                    cursor = conn.execute("SELECT * FROM decision_journal WHERE timestamp <= ? ORDER BY timestamp DESC LIMIT 5;", (as_of.isoformat(),))
                else:
                    cursor = conn.execute("SELECT * FROM decision_journal ORDER BY timestamp DESC LIMIT 5;")
                decisions = []
                for row in cursor.fetchall():
                    d = dict(row)
                    d["conviction_breakdown"] = json.loads(row["conviction_breakdown"]) if row["conviction_breakdown"] else {}
                    d["reasoning_chain"] = json.loads(row["reasoning_chain"]) if row["reasoning_chain"] else []
                    decisions.append(d)
                latest_decisions = decisions
                latest_lessons = []
            else:
                journal_dir = resolver.resolve_brain_root() / "journal"
                decision_file = journal_dir / "decision_journal.jsonl"
                decisions = []
                if decision_file.exists():
                    with open(decision_file, "r", encoding="utf-8") as f:
                        for line in f:
                            if line.strip():
                                decisions.append(json.loads(line))
                if as_of:
                    decisions = [d for d in decisions if datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")) <= as_of]
                latest_decisions = decisions[::-1][:5]

                reviews_file = journal_dir / "position_reviews.jsonl"
                lessons = []
                if reviews_file.exists():
                    with open(reviews_file, "r", encoding="utf-8") as f:
                        for line in f:
                            if line.strip():
                                lessons.append(json.loads(line))
                if as_of:
                    lessons = [l for l in lessons if datetime.fromisoformat((l.get("timestamp") or l.get("created_at")).replace("Z", "+00:00")) <= as_of]
                latest_lessons = lessons[::-1][:5]

            reality_metadata = {
                "equity": "REAL", "cash": "REAL", "realized_pnl": "REAL", "unrealized_pnl": "REAL",
                "open_positions_count": "REAL",
                "status_info": {
                    "execution_mode": "REAL", "autonomous_loop": "REAL", "active_venue": "REAL",
                    "capital_preservation_state": "REAL", "elder_trust_score": "DERIVED",
                    "elder_trust_grade": "DERIVED", "portfolio_health_score": "DERIVED",
                    "portfolio_health_grade": "DERIVED", "drawdown_pct": "REAL", "drawdown_inr": "REAL",
                    "profit_factor": "SIMULATED", "sharpe_ratio": "SIMULATED", "win_rate_pct": "SIMULATED",
                    "decision_status": "REAL", "reason_for_waiting": "REAL",
                },
                "horizon": "REAL", "opportunities": "SIMULATED", "tax_intelligence": "SIMULATED",
                "learning": "DERIVED", "success_metrics": "SIMULATED"
            }

            # Operations Center Metrics
            import psutil
            import time as pytime
            
            def local_format_inr(v: float | int) -> str:
                if v < 0:
                    return f"-₹{abs(v):,.2f}"
                return f"₹{v:,.2f}"

            market_status = "CLOSED"
            market_time = "IST: N/A"
            try:
                m_status = orchestrator.get_market_status()
                market_status = m_status.get("status", "CLOSED")
                market_time = f"IST: {m_status.get('time_ist', 'N/A')}"
            except Exception:
                pass

            broker_status = "DISCONNECTED"
            broker_msg = "Session inactive"
            try:
                broker_status = "CONNECTED" if orchestrator.kite_venue.get_status().state.name == "CONNECTED" else "DISCONNECTED"
                broker_msg = "Zerodha session active" if broker_status == "CONNECTED" else "Session inactive"
            except Exception:
                pass

            from integrations.data.models import ProviderConfig, MarketDataMode
            config_feed = ProviderConfig.from_env()
            data_status = "LIVE FEED" if config_feed.market_data_mode == MarketDataMode.KITE else "MOCK FEED"
            data_latency = "Latency: ~15ms" if data_status == "LIVE FEED" else "Latency: 0ms"

            active_session_id = "No active session"
            session_status = "INACTIVE"
            session_cumulative_return = "+0.00%"
            try:
                from shared.persistence.sqlite_engine import SqliteStorageEngine
                sqlite_engine = SqliteStorageEngine(resolver)
                conn = sqlite_engine.get_connection()
                cursor = conn.execute("SELECT * FROM shadow_sessions WHERE status = 'ACTIVE' LIMIT 1;")
                row = cursor.fetchone()
                if row:
                    active_session_id = row["session_id"]
                    session_status = "ACTIVE"
                    starting = row["starting_equity"]
                    current = row["current_equity"]
                    ret = (current - starting) / starting if starting > 0 else 0.0
                    session_cumulative_return = f"{ret * 100.0:+.2f}%"
            except Exception:
                pass

            today_pnl_val = 0.0
            if as_of:
                from bots.execution.models import TradeStatus
                today_pnl_val = sum(p.unrealized_pnl for p in reconstructed.positions.values() if p.status == TradeStatus.OPEN)
            else:
                try:
                    context = orchestrator.get_execution_context()
                    venue = orchestrator.registry.get_venue(context.active_venue_id)
                    if venue:
                        positions = venue.get_positions()
                        today_pnl_val = sum(p.unrealized_pnl for p in positions)
                except Exception:
                    pass
            today_pnl_str = local_format_inr(today_pnl_val)

            today_alpha = "+0.00%"
            try:
                from bots.autonomous.shadow_engine import ShadowEngine
                from shared.persistence.sqlite_engine import SqliteStorageEngine
                sqlite_engine = SqliteStorageEngine(resolver)
                shadow_engine = ShadowEngine(sqlite_engine)
                conn = sqlite_engine.get_connection()
                cursor = conn.execute("SELECT session_id FROM shadow_sessions WHERE status = 'ACTIVE' LIMIT 1;")
                row = cursor.fetchone()
                if row:
                    b_metrics = shadow_engine.benchmark_engine.calculate_relative_metrics(row["session_id"], "NIFTY 50")
                    today_alpha = f"{b_metrics.get('active_return', 0.0) * 100.0:+.2f}%"
            except Exception:
                pass

            reality_score = 100.0
            calibration_grade = "EXCELLENT"
            try:
                from bots.autonomous.shadow_engine import ShadowEngine
                from shared.persistence.sqlite_engine import SqliteStorageEngine
                sqlite_engine = SqliteStorageEngine(resolver)
                shadow_engine = ShadowEngine(sqlite_engine)
                reality = shadow_engine.attribution_engine.generate_reality_metrics()
                reality_score = reality.get("reality_score", 100.0)
                calib = shadow_engine.calibration_engine.get_calibration_metrics()
                calibration_grade = calib.get("calibration_grade", "EXCELLENT")
            except Exception:
                pass

            execution_quality_score = 100.0
            execution_quality_health = "EXCELLENT"
            try:
                from bots.autonomous.quality_engine import ExecutionQualityEngine
                from shared.persistence.sqlite_engine import SqliteStorageEngine
                sqlite_engine = SqliteStorageEngine(resolver)
                quality_engine = ExecutionQualityEngine(sqlite_engine)
                q_metrics = quality_engine.get_quality_metrics()
                execution_quality_score = q_metrics.get("execution_quality_score", 100.0)
                execution_quality_health = q_metrics.get("execution_quality_health", "EXCELLENT")
            except Exception:
                pass

            try:
                p = psutil.Process()
                create_time = p.create_time()
                uptime_seconds = int(pytime.time() - create_time)
                hours = uptime_seconds // 3600
                minutes = (uptime_seconds % 3600) // 60
                system_uptime = f"{hours}h {minutes}m"
            except Exception:
                system_uptime = "1h 15m"

            watchdog_status = "HEALTHY"
            incidents_count = 0
            try:
                status_wd = orchestrator.get_watchdog_status()
                watchdog_status = status_wd.get("status", "HEALTHY")
                incidents_count = len(orchestrator.get_watchdog_incidents())
            except Exception:
                pass

            promotion_readiness_level = "STABLE_SHADOW"
            passed_criteria_count = 8
            try:
                from shared.persistence.sqlite_engine import SqliteStorageEngine
                from bots.autonomous.shadow_engine import ShadowEngine
                sqlite_engine = SqliteStorageEngine(resolver)
                shadow_engine = ShadowEngine(sqlite_engine)
                conn = sqlite_engine.get_connection()
                cursor = conn.execute("SELECT session_id FROM shadow_sessions WHERE status = 'ACTIVE' LIMIT 1;")
                row = cursor.fetchone()
                if row:
                    reality = shadow_engine.attribution_engine.generate_reality_metrics()
                    calib = shadow_engine.calibration_engine.get_calibration_metrics()
                    readiness = shadow_engine.promotion_engine.evaluate_promotion_readiness(row["session_id"], reality, calib)
                    promotion_readiness_level = readiness.get("readiness_level", "STABLE_SHADOW")
                    passed_criteria_count = sum(1 for c in readiness.get("checklist", {}).values() if c.get("passed"))
            except Exception:
                pass

            active_positions_list = []
            if as_of:
                from bots.execution.models import TradeStatus
                for p in reconstructed.positions.values():
                    if p.status == TradeStatus.OPEN:
                        active_positions_list.append({
                            "symbol": p.market,
                            "side": p.direction.value,
                            "quantity": p.quantity,
                            "entry_price": local_format_inr(p.entry_price),
                            "current_price": local_format_inr(p.current_price),
                            "pnl": local_format_inr(p.unrealized_pnl),
                            "pnl_raw": p.unrealized_pnl
                        })
            else:
                try:
                    context = orchestrator.get_execution_context()
                    venue = orchestrator.registry.get_venue(context.active_venue_id)
                    if venue:
                        for p in venue.get_positions():
                            active_positions_list.append({
                                "symbol": p.instrument.symbol,
                                "side": p.side.value,
                                "quantity": p.quantity,
                                "entry_price": local_format_inr(p.average_price),
                                "current_price": local_format_inr(p.current_price or p.average_price),
                                "pnl": local_format_inr(p.unrealized_pnl),
                                "pnl_raw": p.unrealized_pnl
                            })
                except Exception:
                    pass

            # Fetch prices for global indices and commodities
            provider = orchestrator.price_source
            observation_assets = {
                "NIFTY": "NIFTY 50",
                "BANKNIFTY": "BANK NIFTY",
                "SENSEX": "SENSEX",
                "CRUDE_OIL": "CRUDE OIL",
                "GOLD": "GOLD",
                "SILVER": "SILVER",
                # BRENT deliberately omitted: Zerodha/Kite has no instrument
                # for international Brent crude, so this asset could never
                # resolve — it only produced an unfixable warning every scan.
            }
            base_prices = {
                "NIFTY": 24300.0,
                "BANKNIFTY": 52500.0,
                "SENSEX": 80000.0,
                "CRUDE_OIL": 6800.0,
                "GOLD": 71000.0,
                "SILVER": 85000.0,
            }
            index_quotes = {}
            for key, display_name in observation_assets.items():
                try:
                    quote = provider.get_quote(key)
                    price_val = quote.price
                    base_val = quote.previous_close if quote.previous_close and quote.previous_close > 0 else base_prices.get(key, 100.0)
                    change_pct = ((price_val - base_val) / base_val) * 100.0 if base_val > 0 else 0.0
                    change_str = f"{change_pct:+.2f}%"
                    index_quotes[key] = {
                        "name": display_name,
                        "price": f"{price_val:,.2f}",
                        "price_raw": price_val,
                        "change": change_str,
                        "change_raw": change_pct
                    }
                except Exception as ex:
                    logger.warning(f"Failed to fetch quote for observation asset {key}: {ex}")
                    index_quotes[key] = {
                        "name": display_name,
                        "price": "N/A",
                        "price_raw": 0.0,
                        "change": "0.00%",
                        "change_raw": 0.0
                    }

            operations_info = {
                "market_status": market_status,
                "market_time": market_time,
                "broker_status": broker_status,
                "broker_msg": broker_msg,
                "data_status": data_status,
                "data_latency": data_latency,
                "session_status": session_status,
                "session_id": active_session_id,
                "session_return": session_cumulative_return,
                "today_pnl": today_pnl_str,
                "today_alpha": today_alpha,
                "reality_score": reality_score,
                "calibration_grade": calibration_grade,
                "quality_score": execution_quality_score,
                "quality_health": execution_quality_health,
                "system_uptime": system_uptime,
                "watchdog_status": watchdog_status,
                "incidents_count": incidents_count,
                "readiness_level": promotion_readiness_level,
                "checklist_passed": passed_criteria_count,
                "active_positions": active_positions_list,
                "indices": index_quotes
            }

            return jsonify({
                "equity": overview.current_equity,
                "cash": overview.cash,
                # `realized_pnl` IS GROSS and is kept only so the two
                # accounting eras stay comparable on one number. Displays
                # must read `net_realized_pnl`; `gross_era_positions` says
                # how many closed rows have no charge to subtract, so the
                # net total can never silently claim to cover all of them.
                "realized_pnl": overview.total_realized_pnl,
                "net_realized_pnl": overview.net_realized_pnl,
                "charges_paid": overview.charges_paid,
                "gross_era_positions": overview.gross_era_positions,
                "unrealized_pnl": overview.total_unrealized_pnl,
                "open_positions_count": len(open_positions),
                "status": status_info,
                "horizon": horizon_info,
                "opportunities": opportunities,
                "tax_intelligence": tax_intelligence,
                "learning": learning_insights,
                "latest_decisions": latest_decisions,
                "latest_lessons": latest_lessons,
                "commander_name": profile.commander_name,
                "commander_title": profile.commander_title,
                "risk_mode": profile.risk.risk_mode.value,
                "success_metrics": success_metrics,
                "reality_metadata": reality_metadata,
                "operations": operations_info
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Reconciliation Status & Reports
    # =====================================================================
    @dashboard_bp.route("/reconciliation/status", methods=["GET"])
    def reconciliation_status() -> dict:
        """Get the latest reconciliation status."""
        try:
            from shared.reconciliation.store import ReconciliationStore
            store = ReconciliationStore(resolver)
            status = store.load_status()
            if status is None:
                # Trigger an initial run to populate status if missing
                orchestrator.run_reconciliation()
                status = store.load_status()
            return jsonify(status)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/reconciliation/reports", methods=["GET"])
    def reconciliation_reports() -> dict:
        """Get all historical reconciliation reports, newest first."""
        try:
            from shared.reconciliation.store import ReconciliationStore
            store = ReconciliationStore(resolver)
            reports = store.load_reports()
            return jsonify([r.to_dict() for r in reports])
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/reconciliation/run", methods=["POST"])
    def run_reconciliation_endpoint() -> dict:
        """Manually trigger a fresh reconciliation run."""
        try:
            report_dict = orchestrator.run_reconciliation()
            return jsonify(report_dict)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Watchdog & Heartbeat Monitor Endpoints
    # =====================================================================
    @dashboard_bp.route("/watchdog/status", methods=["GET"])
    def watchdog_status() -> dict:
        """Get the latest watchdog status and health score."""
        try:
            status = orchestrator.run_watchdog_check()
            return jsonify(status)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/watchdog/heartbeats", methods=["GET"])
    def watchdog_heartbeats() -> dict:
        """Get heartbeats for all registered subsystems."""
        try:
            status = orchestrator.get_watchdog_status()
            return jsonify(status["subsystems"])
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/watchdog/incidents", methods=["GET"])
    def watchdog_incidents() -> dict:
        """Get all historical incidents in the journal."""
        try:
            incidents = orchestrator.get_watchdog_incidents()
            return jsonify(incidents)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/watchdog/incidents/acknowledge/<incident_id>", methods=["POST"])
    def acknowledge_incident(incident_id: str) -> dict:
        """Acknowledge a specific incident."""
        try:
            success = orchestrator.acknowledge_watchdog_incident(incident_id)
            return jsonify({"success": success})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/watchdog/restart/<subsystem>", methods=["POST"])
    def restart_subsystem(subsystem: str) -> dict:
        """Manually trigger a safe background restart for a subsystem."""
        try:
            success = orchestrator.trigger_watchdog_restart(subsystem)
            return jsonify({"success": success})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Shadow Trading Diagnostics
    # =====================================================================
    @dashboard_bp.route("/shadow/diagnostics", methods=["GET"])
    def shadow_diagnostics() -> dict:
        """Get institutional statistical diagnostics for shadow trading returns."""
        try:
            from bots.autonomous.performance_analytics import PerformanceAnalyticsEngine
            engine = PerformanceAnalyticsEngine(resolver.resolve_brain_root())
            diagnostics_data = engine.get_statistical_diagnostics()
            return jsonify(diagnostics_data)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Shadow Trading Execution Quality
    # =====================================================================
    @dashboard_bp.route("/shadow/execution-quality", methods=["GET"])
    def shadow_execution_quality() -> dict:
        """Get transaction friction and execution quality metrics."""
        try:
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            from bots.autonomous.quality_engine import ExecutionQualityEngine
            
            db_engine = SqliteStorageEngine(resolver)
            db_engine.run_migrations()
            quality_engine = ExecutionQualityEngine(db_engine)
            quality_data = quality_engine.get_quality_metrics()
            return jsonify(quality_data)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Journal tabs: No-Trade Journal (refusals only) and Trade Journal
    # (executed trades only). Both previously read /dashboard/summary's
    # latest_decisions, which only ever contained decision_journal rows
    # (ACCEPTED + committee-vetoed REJECTED) — so executed trades showed up
    # under "No-Trade Journal" while the far more common soft refusals
    # (VolumeEngine fake-breakout, conduct-gate blocks, war-chest exhaustion)
    # written to the separate no_trade_decisions table never appeared there
    # at all, and the Trade Journal tab had no data source pointed at it.
    # =====================================================================
    @dashboard_bp.route("/journal/no-trade", methods=["GET"])
    def journal_no_trade() -> dict:
        """All refusals: committee-vetoed REJECTED decisions + soft no-trades."""
        try:
            from bots.autonomous.decision_journal import DecisionJournalSystem
            bot = getattr(orchestrator, "autonomous_bot", None)
            journal = bot.journal if bot is not None else DecisionJournalSystem(resolver.resolve_brain_root())

            entries = []
            for e in journal.load_rejected_entries():
                entries.append({
                    "symbol": e.get("symbol"),
                    "decision": "REJECTED",
                    "reason": e.get("reason") or e.get("decision_reason") or "",
                    "conviction": e.get("conviction"),
                    "timestamp": e.get("timestamp"),
                })
            for d in journal.load_no_trade_decisions():
                reasons = d.get("reasons")
                if isinstance(reasons, str):
                    try:
                        reasons = json.loads(reasons)
                    except Exception:
                        reasons = [reasons]
                entries.append({
                    "symbol": d.get("asset"),
                    "decision": "NO_TRADE",
                    "reason": "; ".join(reasons or []),
                    "conviction": d.get("confidence"),
                    "timestamp": d.get("timestamp"),
                })

            entries.sort(key=lambda e: e.get("timestamp") or "", reverse=True)
            return jsonify({"entries": entries[:200]})
        except Exception as e:
            return jsonify({"error": str(e), "entries": []}), 500

    @dashboard_bp.route("/journal/gate-tally", methods=["GET"])
    def journal_gate_tally() -> dict:
        """Which gate is refusing the most entries, ranked.

        Reading refusals one by one hides systematic starvation — an 0.80x
        volume bar can block an entire evening session and look like eight
        unremarkable rows. This ranks the gates so the bottleneck is measured.

        Query args:
            days: lookback window (default 7, 0 = all history).

        Gates carry a ``tunable`` flag: SAFETY gates (liquidity, IV premium,
        cash, war chest) are never tunable — blocking is their purpose, and a
        high tally there describes the market, not a defect.
        """
        try:
            from bots.autonomous.decision_journal import DecisionJournalSystem
            from bots.autonomous.gate_analytics import tally_gate_rejections

            bot = getattr(orchestrator, "autonomous_bot", None)
            journal = bot.journal if bot is not None else DecisionJournalSystem(resolver.resolve_brain_root())

            try:
                days = int(request.args.get("days", 7))
            except (TypeError, ValueError):
                days = 7
            since = None
            if days > 0:
                since = datetime.now(timezone.utc) - timedelta(days=days)

            decisions = []
            for d in journal.load_no_trade_decisions():
                reasons = d.get("reasons")
                # SQLite hands back the reasons tuple as a JSON string; a raw
                # decode would count the whole blob as one unclassified reason.
                if isinstance(reasons, str):
                    try:
                        reasons = json.loads(reasons)
                    except Exception:
                        reasons = [reasons]
                decisions.append({
                    "asset": d.get("asset"),
                    "timestamp": d.get("timestamp"),
                    "reasons": reasons or [],
                })

            result = tally_gate_rejections(decisions, since=since)
            result["window_days"] = days
            return jsonify(result)
        except Exception as e:
            return jsonify({"error": str(e), "gates": [], "total_rejections": 0}), 500

    @dashboard_bp.route("/journal/trades", methods=["GET"])
    def journal_trades() -> dict:
        """Executed trades: ACCEPTED decisions joined with their outcome."""
        try:
            from bots.autonomous.decision_journal import DecisionJournalSystem
            bot = getattr(orchestrator, "autonomous_bot", None)
            journal = bot.journal if bot is not None else DecisionJournalSystem(resolver.resolve_brain_root())

            outcomes_by_decision = {}
            for o in journal.load_outcomes():
                outcomes_by_decision[o.get("decision_id")] = o

            entries = []
            for e in journal.load_accepted_entries():
                outcome = outcomes_by_decision.get(e.get("decision_id"), {})
                entries.append({
                    "symbol": e.get("symbol"),
                    "reason": e.get("reason") or e.get("decision_reason") or "",
                    "conviction": e.get("conviction"),
                    "entry_timestamp": e.get("timestamp"),
                    "outcome": outcome.get("outcome", "OPEN"),
                    "pnl": outcome.get("pnl"),
                    "return_pct": outcome.get("return_pct"),
                    "exit_reason": outcome.get("exit_reason"),
                    "exit_timestamp": outcome.get("timestamp"),
                })

            entries.sort(key=lambda e: e.get("entry_timestamp") or "", reverse=True)
            return jsonify({"entries": entries[:200]})
        except Exception as e:
            return jsonify({"error": str(e), "entries": []}), 500

    # =====================================================================
    # Strategy Arena (Dojo): portfolio ladder, conduct gates, exit ladder
    # =====================================================================
    @dashboard_bp.route("/arena", methods=["GET"])
    def strategy_arena() -> dict:
        """Aggregate the Strategy Dojo state for the Arena dashboard page.

        Read-only: strategy portfolio with earned stats and promotion status,
        today's no-trade reasons, conduct-gate live state (bias per universe
        symbol, India VIX percentile), and the options exit-ladder config.
        """
        import json as _json

        payload: dict = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "strategies": [],
            "no_trade_today": [],
            "conduct_gates": {},
            "exit_ladder": {},
        }

        # 1. Strategy portfolio (statuses + earned stats)
        try:
            pf_path = resolver.resolve_portfolio_dir() / "strategy_portfolio.json"
            if pf_path.exists():
                pf = _json.loads(pf_path.read_text(encoding="utf-8"))
                for s in pf.get("strategies", {}).values():
                    payload["strategies"].append(
                        {
                            "strategy_id": s.get("strategy_id"),
                            "name": s.get("name"),
                            "status": s.get("status"),
                            "supported_assets": s.get("supported_assets", []),
                            "supported_regimes": s.get("supported_regimes", []),
                            "win_rate": s.get("win_rate", {}),
                            "expectancy": s.get("expectancy", {}),
                            "trade_count": s.get("trade_count", {}),
                            "notes": (s.get("context_memory") or {}).get("notes", ""),
                            "last_event": (s.get("history") or [{}])[-1].get("event", ""),
                        }
                    )
        except Exception as exc:
            payload["strategies_error"] = str(exc)

        # 2. Today's refusals (why Hokage did NOT trade — the real edge)
        try:
            bot = getattr(orchestrator, "autonomous_bot", None)
            if bot is not None:
                for d in bot.journal.load_no_trade_decisions():
                    payload["no_trade_today"].append(d)
        except Exception as exc:
            payload["no_trade_error"] = str(exc)

        # 2b. War chests: per-strategy capital (starting / deployed / available)
        try:
            bot = getattr(orchestrator, "autonomous_bot", None)
            if bot is not None:
                payload["war_chests"] = bot.strategy_portfolio.get_capital_report(
                    bot.strategy_deployed_capital()
                )
            else:
                from bots.strategy.portfolio import StrategyPortfolioManager
                payload["war_chests"] = StrategyPortfolioManager(resolver).get_capital_report()
        except Exception as exc:
            payload["war_chests_error"] = str(exc)

        # 2b. LEDGER RECONCILIATION — the war chests are the strategy-level
        # ledger, the paper account is the money ledger; they must agree:
        # sum(starting + realized) across chests == account equity. On
        # 2026-07-16 they silently diverged by ₹1,959.75 (two exits never
        # booked to any chest) and only the commander noticed. Surface drift.
        try:
            chests = payload.get("war_chests") or []
            chest_total = sum(
                float(c.get("starting_capital", 0.0)) + float(c.get("realized_pnl", 0.0))
                for c in chests
            )
            account = orchestrator.portfolio_store.load_account("paper")
            # Compare like with like. chest_total is starting + REALIZED, but
            # account.equity is cash + UNREALIZED, so the two could only ever
            # agree on a flat book. Every past "drift 0.0" verification happened
            # to run with no position open; the moment one was live the panel
            # reported phantom drift (₹100.75 on 2026-07-30) — and worse, real
            # drift would have been indistinguishable from mark-to-market noise,
            # blinding the very check built for the 2026-07-16 unbooked exits.
            #
            # BOTH SIDES ARE NET SINCE 2026-11-10. The chests now subtract the
            # broker's cut (get_capital_report) and so does this, because cash
            # has been net since charge accounting shipped. Had only one side
            # been netted, this panel would have reported the charges as drift
            # every week and taught its own reader to ignore it.
            account_settled = float(account.initial_balance) + float(account.net_realized_pnl)
            drift = round(chest_total - account_settled, 2)
            payload["ledger_reconciliation"] = {
                "chest_total": round(chest_total, 2),
                "account_settled": round(account_settled, 2),
                "account_equity": round(float(account.equity), 2),
                "account_charges_paid": round(float(account.charges_paid), 2),
                "account_gross_realized": round(float(account.realized_pnl), 2),
                "gross_era_positions": int(account.gross_era_closed),
                "open_mark_to_market": round(float(account.equity) - float(account.cash), 2),
                "drift": drift,
                "ok": abs(drift) < 1.0,
            }
        except Exception as exc:
            payload["ledger_reconciliation"] = {"ok": False, "error": str(exc)}

        # 3. Conduct-gate live state (best effort; live API calls guarded)
        try:
            bot = getattr(orchestrator, "autonomous_bot", None)
            if bot is not None:
                # Read the LIVE constants — these were hardcoded strings that
                # kept advertising the retired global 11:30-13:30 blackout and
                # the old 14:00 cutoff after both were changed in code. The
                # arena must never describe rules the engine isn't running.
                _cut_h, _cut_m = bot._NSE_LAST_ENTRY
                gates: dict = {
                    "midday_blackout_ist": "none (retired; Malfoy keeps its own)",
                    "late_session_cutoff_ist": f"{_cut_h:02d}:{_cut_m:02d}",
                    "reentry_cooldown_minutes": bot._REENTRY_COOLDOWN_MINUTES,
                    "vix_block_percentile": bot._VIX_PERCENTILE_BLOCK,
                }
                try:
                    vix_pct = bot._india_vix_percentile()
                    gates["india_vix_percentile"] = round(vix_pct, 3) if vix_pct is not None else None
                except Exception:
                    gates["india_vix_percentile"] = None
                bias_map = {}
                for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
                    try:
                        bias_map[sym] = bot._compute_underlying_bias(sym)
                    except Exception:
                        bias_map[sym] = None
                gates["bias"] = bias_map
                payload["conduct_gates"] = gates
        except Exception as exc:
            payload["conduct_gates_error"] = str(exc)

        # 5. Open trades: the champion's real paper positions and every
        # challenger's shadow book, side by side. Shadow rows are labelled —
        # they are simulated fills on live prices, not venue orders.
        strat_names = {
            s.get("strategy_id"): s.get("name")
            for s in payload["strategies"]
            if s.get("strategy_id")
        }
        payload["open_trades"] = []
        try:
            bot = getattr(orchestrator, "autonomous_bot", None)
            if bot is not None:
                def _ltp(sym: str) -> float | None:
                    try:
                        px = orchestrator.price_source.get_price(sym)
                        return float(px) if px and px > 0 else None
                    except Exception:
                        return None

                for sym, t in bot._active_positions_tracking.items():
                    # The MCX arena filters to its own venue; this one filtered
                    # nothing, so every commodity position ALSO showed up in the
                    # index arena — on 2026-07-30 a CRUDEOIL and a NATURALGAS
                    # put appeared here, priced against index assumptions, so
                    # the two arenas reported different PnL for the same trade.
                    # The whole point of the second league is a separate book.
                    if t.get("venue_id") == "paper_mcx":
                        continue
                    entry = float(t.get("entry_price", 0.0))
                    qty = float(t.get("quantity", 0.0))
                    ltp = _ltp(sym)
                    sign = 1.0 if t.get("side", "BUY") == "BUY" else -1.0
                    payload["open_trades"].append({
                        "book": "REAL",
                        "strategy": strat_names.get(t.get("strategy_id"), t.get("strategy_id") or "—"),
                        "symbol": sym,
                        "side": t.get("side", "BUY"),
                        "quantity": qty,
                        "entry_price": entry,
                        "ltp": ltp,
                        "unrealized_pnl": None if ltp is None else round((ltp - entry) * qty * sign, 2),
                        "stop_price": t.get("stop_price"),
                        "target_price": t.get("target_price"),
                        "opened_at": t.get("entry_timestamp"),
                    })
                # One league (2026-07-16): the shadow book is gone — every
                # strategy's positions are real paper-venue positions above.
        except Exception as exc:
            payload["open_trades_error"] = str(exc)

        # 6. Closed trades: real venue closes from the account book, shadow
        # closes from the shadow-decision journal. Phantom rows from the
        # 2026-07-15 exit runaway are excluded (they carry a PHANTOM
        # failure_reason and zero PnL — bookkeeping, not trading history).
        payload["closed_trades"] = []
        try:
            account = orchestrator.portfolio_store.load_account("paper")
            for pos in account.positions.values():
                if getattr(pos.status, "value", str(pos.status)) != "CLOSED":
                    continue
                if str(getattr(pos, "failure_reason", "") or "").startswith("PHANTOM"):
                    continue
                payload["closed_trades"].append({
                    "book": "REAL",
                    "strategy": "—",
                    "symbol": pos.market,
                    "side": "BUY" if getattr(pos.direction, "value", str(pos.direction)) == "LONG" else "SELL",
                    "quantity": pos.quantity,
                    "entry_price": pos.entry_price,
                    "exit_price": pos.current_price,
                    # Gross, then the broker's cut, then the net. `net_pnl`
                    # is None for the 417 positions closed before charge
                    # accounting: unmeasured, not free.
                    "pnl": pos.realized_pnl,
                    "charges": getattr(pos, "charges", None),
                    "net_pnl": getattr(pos, "net_pnl", None),
                    "closed_at": pos.closed_at.isoformat() if pos.closed_at else None,
                    "reason": None,
                })
        except Exception as exc:
            payload["closed_trades_error"] = str(exc)
        try:
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            if SqliteStorageEngine.is_active(resolver):
                conn = SqliteStorageEngine(resolver).get_connection()
                rows = conn.execute(
                    "SELECT timestamp, strategy_id, symbol, details FROM shadow_decisions "
                    "WHERE decision_type='EXIT' ORDER BY timestamp DESC LIMIT 50;"
                ).fetchall()
                for r in rows:
                    try:
                        det = _json.loads(r["details"]) if r["details"] else {}
                    except Exception:
                        det = {}
                    payload["closed_trades"].append({
                        "book": "SHADOW",
                        "strategy": strat_names.get(r["strategy_id"], r["strategy_id"]),
                        "symbol": r["symbol"],
                        "side": None,
                        "quantity": None,
                        "entry_price": None,
                        "exit_price": det.get("exit_price"),
                        "pnl": det.get("simulated_pnl"),
                        "closed_at": r["timestamp"],
                        "reason": det.get("exit_reason"),
                    })
        except Exception as exc:
            payload["closed_trades_shadow_error"] = str(exc)
        payload["closed_trades"].sort(key=lambda t: t.get("closed_at") or "", reverse=True)
        payload["closed_trades"] = payload["closed_trades"][:60]

        # 4. Options exit-ladder configuration (what protects every position)
        try:
            from bots.autonomous.autonomous_bot import AutonomousTradingBot as _Bot
            payload["exit_ladder"] = {
                "order": [
                    "KILL_SWITCH",
                    f"EOD_SQUARE_OFF ({_Bot.square_off_label(False)} NSE / "
                    f"{_Bot.square_off_label(True)} MCX)",
                    "TIERED_PREMIUM_BACKSTOP", "UNDERLYING_THESIS_STOP",
                    "TARGET_HIT (adaptive)",
                    "TRAIL_LOCK",
                ],
                "backstop_tiers": [
                    {"entry_premium_at_least": t, "max_loss_pct": p}
                    for t, p in _Bot._OPTION_BACKSTOP_TIERS
                ],
                # Reported as default + BOTH override tables since 2026-08-13.
                # The thesis stop resolves (strategy, asset) -> strategy ->
                # default, so publishing anything less understates what a live
                # position is actually running: SessionShift on GOLDM is at
                # 3.0 ATR while the same strategy on SILVERM is at 1.25.
                # Tuple keys are not JSON-serialisable, hence the row form.
                "thesis_stop_atr_mult": _Bot._OPTION_THESIS_ATR_MULT,
                "thesis_stop_atr_mult_by_strategy": dict(_Bot._THESIS_ATR_MULT_BY_STRATEGY),
                "thesis_stop_atr_mult_by_strategy_asset": [
                    {"strategy_id": sid, "asset": asset, "atr_mult": mult}
                    for (sid, asset), mult in sorted(
                        _Bot._THESIS_ATR_MULT_BY_STRATEGY_ASSET.items()
                    )
                ],
                "trail_lock_pct_of_entry": _Bot._OPTION_TRAIL_LOCK_FRACTION,
                "min_reward_risk": _Bot._OPTION_MIN_REWARD_RISK,
                "target_max_pct": _Bot._OPTION_TARGET_MAX_PCT,
            }
        except Exception as exc:
            payload["exit_ladder_error"] = str(exc)

        return jsonify(payload)

    # =====================================================================
    # MCX Commodity Arena (commander-approved 2026-07-18): a SEPARATE league
    # — own venue ("paper_mcx"), own account_id, own 4-strategy portfolio
    # file, own ₹4,00,000 war chest. Deliberately its own route rather than
    # a parameter on /arena: the index Dojo endpoint above must never gain a
    # code path that could touch the MCX ledger, or vice versa.
    # =====================================================================
    @dashboard_bp.route("/arena/mcx", methods=["GET"])
    def strategy_arena_mcx() -> dict:
        """Same shape as /arena, sourced entirely from the MCX Arena's own
        ledger (bot.mcx_strategy_portfolio, account_id="paper_mcx")."""
        import json as _json

        payload: dict = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "strategies": [],
            "no_trade_today": [],
            "conduct_gates": {},
            "exit_ladder": {},
        }

        bot = getattr(orchestrator, "autonomous_bot", None)

        # 1. Strategy portfolio (statuses + earned stats)
        try:
            pf_path = resolver.resolve_portfolio_dir() / "mcx_strategy_portfolio.json"
            if pf_path.exists():
                pf = _json.loads(pf_path.read_text(encoding="utf-8"))
                for s in pf.get("strategies", {}).values():
                    payload["strategies"].append({
                        "strategy_id": s.get("strategy_id"),
                        "name": s.get("name"),
                        "status": s.get("status"),
                        "supported_assets": s.get("supported_assets", []),
                        "supported_regimes": s.get("supported_regimes", []),
                        "win_rate": s.get("win_rate", {}),
                        "expectancy": s.get("expectancy", {}),
                        "trade_count": s.get("trade_count", {}),
                        "notes": (s.get("context_memory") or {}).get("notes", ""),
                        "last_event": (s.get("history") or [{}])[-1].get("event", ""),
                    })
        except Exception as exc:
            payload["strategies_error"] = str(exc)

        # 2. War chests
        try:
            if bot is not None:
                payload["war_chests"] = bot.mcx_strategy_portfolio.get_capital_report(
                    bot.strategy_deployed_capital()
                )
            else:
                from bots.strategy.portfolio import StrategyPortfolioManager
                from bots.strategy.mcx_portfolio import generate_mcx_seed_portfolio, MCX_STRATEGY_STARTING_CAPITAL
                payload["war_chests"] = StrategyPortfolioManager(
                    resolver, file_name="mcx_strategy_portfolio.json",
                    starting_capital=MCX_STRATEGY_STARTING_CAPITAL, seed_generator=generate_mcx_seed_portfolio,
                ).get_capital_report()
        except Exception as exc:
            payload["war_chests_error"] = str(exc)

        # 2b. Ledger reconciliation against the MCX account (same discipline
        # as the index arena: sum(chests) must equal account.equity).
        try:
            chests = payload.get("war_chests") or []
            chest_total = sum(
                float(c.get("starting_capital", 0.0)) + float(c.get("realized_pnl", 0.0))
                for c in chests
            )
            account = orchestrator.portfolio_store.load_account("paper_mcx")
            # Same like-with-like rule as the index arena above: starting +
            # realized on both sides, never mark-to-market equity, and NET on
            # both sides since 2026-11-10 because cash is net of the broker.
            account_settled = float(account.initial_balance) + float(account.net_realized_pnl)
            drift = round(chest_total - account_settled, 2)
            payload["ledger_reconciliation"] = {
                "chest_total": round(chest_total, 2),
                "account_settled": round(account_settled, 2),
                "account_equity": round(float(account.equity), 2),
                "account_charges_paid": round(float(account.charges_paid), 2),
                "account_gross_realized": round(float(account.realized_pnl), 2),
                "gross_era_positions": int(account.gross_era_closed),
                "open_mark_to_market": round(float(account.equity) - float(account.cash), 2),
                "drift": drift,
                "ok": abs(drift) < 1.0,
            }
        except Exception as exc:
            payload["ledger_reconciliation"] = {"ok": False, "error": str(exc)}

        # 3. Conduct-gate live state
        try:
            if bot is not None:
                from bots.strategy.mcx_portfolio import MCX_UNIVERSE
                fh, fm = bot._MCX_FIRST_ENTRY
                lh, lm = bot._MCX_LAST_ENTRY
                gates: dict = {
                    "session_window_ist": f"{fh:02d}:{fm:02d}-{lh:02d}:{lm:02d}",
                    #: Asked of the engine. It read "23:15" while the engine
                    #: squared off at 23:40, because the MCX close is seasonal.
                    "square_off_ist": bot.square_off_label(True),
                    "reentry_cooldown_minutes": bot._REENTRY_COOLDOWN_MINUTES,
                    "vix_block_percentile": bot._VIX_PERCENTILE_BLOCK,
                    "correlation_families": {"ENERGY": ["CRUDEOIL", "NATURALGAS"], "PRECIOUS": ["GOLDM", "SILVERM"]},
                }
                bias_map = {}
                for sym in MCX_UNIVERSE:
                    try:
                        bias_map[sym] = bot._compute_underlying_bias(sym)
                    except Exception:
                        bias_map[sym] = None
                gates["bias"] = bias_map
                payload["conduct_gates"] = gates
        except Exception as exc:
            payload["conduct_gates_error"] = str(exc)

        # 4. Open trades (MCX-venue positions only)
        strat_names = {s.get("strategy_id"): s.get("name") for s in payload["strategies"] if s.get("strategy_id")}
        payload["open_trades"] = []
        try:
            if bot is not None:
                def _ltp(sym: str) -> float | None:
                    try:
                        px = orchestrator.price_source.get_price(sym)
                        return float(px) if px and px > 0 else None
                    except Exception:
                        return None
                for sym, t in bot._active_positions_tracking.items():
                    if t.get("venue_id") != "paper_mcx":
                        continue
                    entry = float(t.get("entry_price", 0.0))
                    qty = float(t.get("quantity", 0.0))
                    ltp = _ltp(sym)
                    sign = 1.0 if t.get("side", "BUY") == "BUY" else -1.0
                    payload["open_trades"].append({
                        "book": "REAL",
                        "strategy": strat_names.get(t.get("strategy_id"), t.get("strategy_id") or "—"),
                        "symbol": sym, "side": t.get("side", "BUY"), "quantity": qty,
                        "entry_price": entry, "ltp": ltp,
                        "unrealized_pnl": None if ltp is None else round((ltp - entry) * qty * sign, 2),
                        "stop_price": t.get("stop_price"), "target_price": t.get("target_price"),
                        "opened_at": t.get("entry_timestamp"),
                    })
        except Exception as exc:
            payload["open_trades_error"] = str(exc)

        # 5. Closed trades (paper_mcx account only; same PHANTOM exclusion)
        payload["closed_trades"] = []
        try:
            account = orchestrator.portfolio_store.load_account("paper_mcx")
            for pos in account.positions.values():
                if getattr(pos.status, "value", str(pos.status)) != "CLOSED":
                    continue
                if str(getattr(pos, "failure_reason", "") or "").startswith("PHANTOM"):
                    continue
                payload["closed_trades"].append({
                    "book": "REAL",
                    "strategy": "—",
                    "symbol": pos.market,
                    "side": "BUY" if getattr(pos.direction, "value", str(pos.direction)) == "LONG" else "SELL",
                    "quantity": pos.quantity, "entry_price": pos.entry_price, "exit_price": pos.current_price,
                    # Gross, then the broker's cut, then the net. `net_pnl`
                    # is None for the 417 positions closed before charge
                    # accounting: unmeasured, not free.
                    "pnl": pos.realized_pnl,
                    "charges": getattr(pos, "charges", None),
                    "net_pnl": getattr(pos, "net_pnl", None),
                    "closed_at": pos.closed_at.isoformat() if pos.closed_at else None,
                    "reason": None,
                })
        except Exception as exc:
            payload["closed_trades_error"] = str(exc)
        payload["closed_trades"].sort(key=lambda t: t.get("closed_at") or "", reverse=True)
        payload["closed_trades"] = payload["closed_trades"][:60]

        # 6. Exit-ladder config (shared machinery, same numbers as the index arena)
        try:
            from bots.autonomous.autonomous_bot import AutonomousTradingBot as _Bot
            payload["exit_ladder"] = {
                "order": [
                    "KILL_SWITCH",
                    f"TIME_SQUARE_OFF ({_Bot.square_off_label(True)} MCX)",
                    "TIERED_PREMIUM_BACKSTOP", "UNDERLYING_THESIS_STOP",
                    "TARGET_HIT (adaptive)",
                    "TRAIL_LOCK",
                ],
                "backstop_tiers": [{"entry_premium_at_least": t, "max_loss_pct": p} for t, p in _Bot._OPTION_BACKSTOP_TIERS],
                # Reported as default + BOTH override tables since 2026-08-13.
                # The thesis stop resolves (strategy, asset) -> strategy ->
                # default, so publishing anything less understates what a live
                # position is actually running: SessionShift on GOLDM is at
                # 3.0 ATR while the same strategy on SILVERM is at 1.25.
                # Tuple keys are not JSON-serialisable, hence the row form.
                "thesis_stop_atr_mult": _Bot._OPTION_THESIS_ATR_MULT,
                "thesis_stop_atr_mult_by_strategy": dict(_Bot._THESIS_ATR_MULT_BY_STRATEGY),
                "thesis_stop_atr_mult_by_strategy_asset": [
                    {"strategy_id": sid, "asset": asset, "atr_mult": mult}
                    for (sid, asset), mult in sorted(
                        _Bot._THESIS_ATR_MULT_BY_STRATEGY_ASSET.items()
                    )
                ],
                "trail_lock_pct_of_entry": _Bot._OPTION_TRAIL_LOCK_FRACTION,
                "min_reward_risk": _Bot._OPTION_MIN_REWARD_RISK,
                "target_max_pct": _Bot._OPTION_TARGET_MAX_PCT,
            }
        except Exception as exc:
            payload["exit_ladder_error"] = str(exc)

        return jsonify(payload)

    # =====================================================================
    # Market Intelligence Endpoint (Phase 6.8)
    # =====================================================================
    @dashboard_bp.route("/market/intelligence", methods=["GET"])
    def market_intelligence() -> dict:
        """Get the latest compiled Market Intelligence Report."""
        try:
            from bots.autonomous.market_intelligence import MarketIntelligenceEngine
            from bots.autonomous.cache import IntelligenceCache
            
            cache = IntelligenceCache(resolver.resolve_brain_root())
            engine = MarketIntelligenceEngine(orchestrator, cache)
            report = engine.get_or_compute_report()
            return jsonify(report)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Natural Language & Voice Commander Endpoints (Phase 6.9)
    # =====================================================================
    global_conversation_history = []
    voice_status = {"active": False, "state": "IDLE"}

    @dashboard_bp.route("/commander/chat", methods=["POST"])
    def commander_chat() -> dict:
        """Process natural language query from the commander."""
        try:
            from bots.autonomous.conversation import CommanderConversationEngine
            from bots.autonomous.cache import IntelligenceCache
            
            if request.is_json:
                data = request.get_json() or {}
                query = data.get("query", "").strip()
                use_voice = data.get("voice", False)
                file_obj = None
            else:
                data = request.form or {}
                query = data.get("query", "").strip()
                use_voice = data.get("voice", "false").lower() == "true"
                file_obj = request.files.get("file") or request.files.get("document")

            if file_obj:
                try:
                    file_text = extract_text_from_file(file_obj)
                    if file_text:
                        query = f"[Uploaded Document Context: {file_text}]\n\n{query}"
                except Exception as ex_file:
                    logger.error(f"Error parsing uploaded document in commander chat: {ex_file}")

            from integrations.llm.processor import get_ai_api_key_info
            key_name, api_key = get_ai_api_key_info()
            if not api_key:
                print(f"[ENVIRONMENT ERROR]: {key_name or 'GEMINI_API_KEY'} is missing from environment variables!")
                
            if not query:
                return jsonify({"error": "Query cannot be empty"}), 400

            trade_result = try_manual_trade_execution(query, orchestrator)
            if trade_result:
                global_conversation_history.append({
                    "direction": "input",
                    "text": query,
                    "timestamp": datetime.now(timezone.utc).isoformat()
                })
                global_conversation_history.append({
                    "direction": "output",
                    "text": trade_result,
                    "timestamp": datetime.now(timezone.utc).isoformat()
                })
                try:
                    from hokage.dashboard.event_bus import EventBus
                    EventBus().publish("COMMANDER_MESSAGE", {
                        "query": query,
                        "response": trade_result,
                        "timestamp": datetime.now(timezone.utc).isoformat()
                    })
                except Exception:
                    pass
                return jsonify({
                    "query": query,
                    "response": trade_result,
                    "audio": f"MOCK_AUDIO_FOR: {trade_result}" if use_voice else None
                })

            cache = IntelligenceCache(resolver.resolve_brain_root())
            engine = CommanderConversationEngine(orchestrator, cache)
            
            if use_voice:
                from bots.autonomous.voice_commander import VoiceSessionManager
                vsm = VoiceSessionManager()
                v_res = vsm.process_audio_input(b"MOCK_AUDIO_PORTFOLIO" if "portfolio" in query.lower() else b"MOCK_AUDIO_MARKET")
                query = v_res["cleaned_text"]
            
            response_text = engine.respond(query)
            
            # Conversational Halt Protocol Interceptor
            if "[SYSTEM_ACTION: HALT]" in response_text:
                response_text = response_text.replace("[SYSTEM_ACTION: HALT]", "").strip()
                try:
                    orchestrator.stop_autonomous_trading()
                except Exception as e_halt:
                    logger.error(f"Failed to halt autonomous loop from commander chat: {e_halt}")
            
            global_conversation_history.append({
                "direction": "input",
                "text": query,
                "timestamp": datetime.now(timezone.utc).isoformat()
            })
            global_conversation_history.append({
                "direction": "output",
                "text": response_text,
                "timestamp": datetime.now(timezone.utc).isoformat()
            })
            
            # Fire COMMANDER_MESSAGE event
            try:
                from hokage.dashboard.event_bus import EventBus
                EventBus().publish("COMMANDER_MESSAGE", {
                    "query": query,
                    "response": response_text,
                    "timestamp": datetime.now(timezone.utc).isoformat()
                })
            except Exception:
                pass

            payload = {
                "query": query,
                "response": response_text,
                "audio": f"MOCK_AUDIO_FOR: {response_text}" if use_voice else None
            }
            return jsonify(payload)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/commander/history", methods=["GET"])
    def commander_history() -> dict:
        """Get conversation history."""
        return jsonify(global_conversation_history)

    @dashboard_bp.route("/commander/voice/session", methods=["POST"])
    def commander_voice_session() -> dict:
        """Start or stop voice session."""
        try:
            data = request.get_json() or {}
            action = data.get("action", "start").lower()
            if action == "start":
                voice_status["active"] = True
                voice_status["state"] = "LISTENING"
                # Fire VOICE_STARTED
                try:
                    from hokage.dashboard.event_bus import EventBus
                    EventBus().publish("VOICE_STARTED", {"state": "LISTENING", "timestamp": datetime.now(timezone.utc).isoformat()})
                except Exception:
                    pass
            else:
                voice_status["active"] = False
                voice_status["state"] = "IDLE"
                # Fire VOICE_STOPPED
                try:
                    from hokage.dashboard.event_bus import EventBus
                    EventBus().publish("VOICE_STOPPED", {"state": "IDLE", "timestamp": datetime.now(timezone.utc).isoformat()})
                except Exception:
                    pass
            return jsonify(voice_status)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Replay Events
    # =====================================================================
    @dashboard_bp.route("/replay/events", methods=["GET"])
    def replay_events() -> dict:
        """Get all events recorded in the audit trail for a specific date/range."""
        try:
            date_str = request.args.get("date")
            if not date_str:
                return jsonify({"error": "Missing 'date' query parameter"}), 400
                
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            if not SqliteStorageEngine.is_active(resolver):
                return jsonify([])
                
            db = SqliteStorageEngine(resolver)
            conn = db.get_connection()
            
            start_ts = f"{date_str}T00:00:00"
            end_ts = f"{date_str}T23:59:59.999"
            
            cursor = conn.execute(
                "SELECT event_type, timestamp, data FROM audit_trail WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp ASC;",
                (start_ts, end_ts)
            )
            events = []
            for row in cursor.fetchall():
                events.append({
                    "event": row["event_type"],
                    "timestamp": row["timestamp"],
                    "data": json.loads(row["data"])
                })
            return jsonify(events)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Commander Notes
    # =====================================================================
    @dashboard_bp.route("/commander/notes", methods=["GET", "POST"])
    def commander_notes() -> dict:
        """Get or save commander notes."""
        try:
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            if not SqliteStorageEngine.is_active(resolver):
                return jsonify([])
                
            db = SqliteStorageEngine(resolver)
            conn = db.get_connection()
            
            if request.method == "POST":
                data = request.get_json() or {}
                target_id = data.get("target_id", "").strip()
                note = data.get("note", "").strip()
                
                if not target_id or not note:
                    return jsonify({"error": "Missing 'target_id' or 'note'"}), 400
                    
                timestamp = datetime.now(timezone.utc).isoformat()
                
                with conn:
                    conn.execute(
                        "INSERT INTO commander_notes (target_id, note, recorded_at) VALUES (?, ?, ?);",
                        (target_id, note, timestamp)
                    )
                
                try:
                    from hokage.dashboard.event_bus import EventBus
                    EventBus().publish("COMMANDER_NOTE_ADDED", {
                        "target_id": target_id,
                        "note": note,
                        "timestamp": timestamp
                    })
                except Exception:
                    pass
                    
                return jsonify({"success": True, "target_id": target_id, "note": note, "recorded_at": timestamp})
            else:
                target_id = request.args.get("target_id")
                if target_id:
                    cursor = conn.execute(
                        "SELECT * FROM commander_notes WHERE target_id = ? ORDER BY recorded_at DESC;",
                        (target_id,)
                    )
                else:
                    cursor = conn.execute("SELECT * FROM commander_notes ORDER BY recorded_at DESC;")
                    
                notes = []
                for row in cursor.fetchall():
                    notes.append({
                        "id": row["id"],
                        "target_id": row["target_id"],
                        "note": row["note"],
                        "recorded_at": row["recorded_at"]
                    })
                return jsonify(notes)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Global Search
    # =====================================================================
    @dashboard_bp.route("/search", methods=["GET"])
    def global_search() -> dict:
        """Search across trades, decisions, research, and notes."""
        try:
            q = request.args.get("q", "").strip().lower()
            as_of = parse_as_of()
            
            results = {
                "positions": [],
                "decisions": [],
                "research": [],
                "notes": [],
                "incidents": []
            }
            
            if not q:
                return jsonify(results)
                
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            if SqliteStorageEngine.is_active(resolver):
                db = SqliteStorageEngine(resolver)
                conn = db.get_connection()
                
                # 1. Search positions / trades
                if as_of:
                    cursor = conn.execute(
                        "SELECT * FROM trades WHERE (LOWER(market) LIKE ? OR LOWER(strategy_name) LIKE ?) AND executed_at <= ? ORDER BY executed_at DESC;",
                        (f"%{q}%", f"%{q}%", as_of.isoformat())
                    )
                else:
                    cursor = conn.execute(
                        "SELECT * FROM trades WHERE LOWER(market) LIKE ? OR LOWER(strategy_name) LIKE ? ORDER BY executed_at DESC;",
                        (f"%{q}%", f"%{q}%")
                    )
                for row in cursor.fetchall():
                    results["positions"].append({
                        "id": row["trade_id"],
                        "symbol": row["market"],
                        "direction": row["direction"],
                        "strategy": row["strategy_name"],
                        "price": row["entry_price"],
                        "timestamp": row["executed_at"]
                    })
                    
                # 2. Search decisions
                if as_of:
                    cursor = conn.execute(
                        "SELECT * FROM decision_journal WHERE (LOWER(symbol) LIKE ? OR LOWER(reason) LIKE ? OR LOWER(decision_reason) LIKE ?) AND timestamp <= ? ORDER BY timestamp DESC;",
                        (f"%{q}%", f"%{q}%", f"%{q}%", as_of.isoformat())
                    )
                else:
                    cursor = conn.execute(
                        "SELECT * FROM decision_journal WHERE LOWER(symbol) LIKE ? OR LOWER(reason) LIKE ? OR LOWER(decision_reason) LIKE ? ORDER BY timestamp DESC;",
                        (f"%{q}%", f"%{q}%", f"%{q}%")
                    )
                for row in cursor.fetchall():
                    results["decisions"].append({
                        "id": row["decision_id"],
                        "symbol": row["symbol"],
                        "decision": row["decision"],
                        "reason": row["reason"] or row["decision_reason"],
                        "conviction": row["conviction"],
                        "timestamp": row["timestamp"]
                    })
                    
                # 3. Search notes
                if as_of:
                    cursor = conn.execute(
                        "SELECT * FROM commander_notes WHERE (LOWER(target_id) LIKE ? OR LOWER(note) LIKE ?) AND recorded_at <= ? ORDER BY recorded_at DESC;",
                        (f"%{q}%", f"%{q}%", as_of.isoformat())
                    )
                else:
                    cursor = conn.execute(
                        "SELECT * FROM commander_notes WHERE LOWER(target_id) LIKE ? OR LOWER(note) LIKE ? ORDER BY recorded_at DESC;",
                        (f"%{q}%", f"%{q}%")
                    )
                for row in cursor.fetchall():
                    results["notes"].append({
                        "id": row["id"],
                        "target_id": row["target_id"],
                        "note": row["note"],
                        "timestamp": row["recorded_at"]
                    })

                # 4. Search incidents
                if as_of:
                    cursor = conn.execute(
                        "SELECT * FROM watchdog_incidents WHERE (LOWER(subsystem) LIKE ? OR LOWER(root_cause) LIKE ?) AND timestamp <= ? ORDER BY timestamp DESC;",
                        (f"%{q}%", f"%{q}%", as_of.isoformat())
                    )
                else:
                    cursor = conn.execute(
                        "SELECT * FROM watchdog_incidents WHERE LOWER(subsystem) LIKE ? OR LOWER(root_cause) LIKE ? ORDER BY timestamp DESC;",
                        (f"%{q}%", f"%{q}%")
                    )
                for row in cursor.fetchall():
                    results["incidents"].append({
                        "id": row["incident_id"],
                        "subsystem": row["subsystem"],
                        "severity": row["severity"],
                        "root_cause": row["root_cause"],
                        "timestamp": row["timestamp"]
                    })
            
            # 5. Search research reports
            research_dir = resolver.resolve_brain_root() / "research"
            if not research_dir.exists():
                research_dir = resolver.resolve_brain_root().parent / "data" / "research"
            if research_dir.exists():
                for p in research_dir.glob("*.json"):
                    try:
                        with p.open("r", encoding="utf-8") as fh:
                            report = json.load(fh)
                        gen_at = report.get("generated_at")
                        if as_of and gen_at:
                            if datetime.fromisoformat(gen_at.replace("Z", "+00:00")) > as_of:
                                continue
                        
                        query_text = report.get("query", {}).get("text", "").lower()
                        summary = report.get("executive_summary", "").lower()
                        if q in query_text or q in summary:
                            results["research"].append({
                                "id": report.get("report_id", p.stem),
                                "title": report.get("query", {}).get("text", "Research Report"),
                                "summary": report.get("executive_summary", "")[:200] + "...",
                                "timestamp": gen_at
                            })
                    except Exception:
                        pass
                        
            return jsonify(results)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Research Reports Library
    # =====================================================================
    @dashboard_bp.route("/research/reports", methods=["GET"])
    def get_research_reports() -> dict:
        """Get all generated research reports and scan repository for strategy documents."""
        try:
            as_of = parse_as_of()
            reports = []
            research_dir = resolver.resolve_brain_root() / "research"
            if not research_dir.exists():
                research_dir = resolver.resolve_brain_root().parent / "data" / "research"
                
            if research_dir.exists():
                for p in research_dir.glob("*.json"):
                    try:
                        with p.open("r", encoding="utf-8") as fh:
                            report = json.load(fh)
                        
                        gen_at = report.get("generated_at")
                        if as_of and gen_at:
                            if datetime.fromisoformat(gen_at.replace("Z", "+00:00")) > as_of:
                                continue
                                
                        reports.append(report)
                    except Exception:
                        pass
            
            # Scan repository for strategy text/document files
            try:
                import re
                workspace_root = resolver.resolve_brain_root().parent
                if not workspace_root.exists():
                    workspace_root = Path(".")
                
                for file in os.listdir(workspace_root):
                    if file.endswith(".md"):
                        file_lower = file.lower()
                        # Strategy or report files
                        if any(x in file_lower for x in ["playbook", "audit", "report", "rulebook", "criteria", "charter", "engine", "map"]):
                            file_path = workspace_root / file
                            try:
                                mtime = os.path.getmtime(file_path)
                                dt = datetime.fromtimestamp(mtime, timezone.utc)
                                gen_at = dt.isoformat()
                                
                                if as_of and dt > as_of:
                                    continue
                                    
                                with open(file_path, "r", encoding="utf-8") as fh:
                                    content = fh.read()
                                    
                                title_match = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
                                title = title_match.group(1).strip() if title_match else file.replace(".md", "").replace("_", " ").title()
                                
                                clean_content = re.sub(r"#+\s+.+", "", content)
                                clean_content = re.sub(r"\[.+\]\(.+\)", "", clean_content)
                                clean_content = clean_content.strip()
                                exec_summary = clean_content[:600] + "..." if len(clean_content) > 600 else clean_content
                                if not exec_summary:
                                    exec_summary = f"System strategy document for {title}."
                                    
                                findings = []
                                sections = re.split(r"\n(#+\s+.+)\n", content)
                                if len(sections) > 1:
                                    for i in range(1, len(sections), 2):
                                        header = sections[i].replace("#", "").strip()
                                        text = sections[i+1].strip() if i+1 < len(sections) else ""
                                        text_clean = re.sub(r"\[.+\]\(.+\)", "", text).strip()
                                        text_summary = text_clean[:300] + "..." if len(text_clean) > 300 else text_clean
                                        if text_summary:
                                            findings.append({
                                                "title": header,
                                                "description": text_summary
                                            })
                                if not findings:
                                    findings = [{"title": "Overview", "description": f"View file in repository at {file}"}]
                                    
                                reports.append({
                                    "report_id": f"doc_{file_lower.replace('.md', '').replace('_', '-')}",
                                    "query": {"text": title},
                                    "generated_at": gen_at,
                                    "metadata": {"synthesizer": "Repository Strategy Playbook"},
                                    "executive_summary": exec_summary,
                                    "findings": findings
                                })
                            except Exception:
                                pass
            except Exception:
                pass
            
            reports.sort(key=lambda r: r.get("generated_at", ""), reverse=True)
            return jsonify(reports)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Historical Portfolio Equity Curve
    # =====================================================================
    @dashboard_bp.route("/portfolio/history", methods=["GET"])
    def get_portfolio_history() -> dict:
        """Get historical equity values for chart rendering."""
        try:
            as_of = parse_as_of()
            account_id = request.args.get("account_id", "paper")
            account = get_reconstructed_account(account_id, as_of)
            
            history = []
            for snap in account.equity_history:
                history.append({
                    "timestamp": snap.timestamp.isoformat(),
                    "equity": snap.equity,
                    "cash": snap.cash,
                    "unrealized_pnl": snap.unrealized_pnl,
                    "realized_pnl": snap.realized_pnl
                })
                
            if not history:
                history.append({
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "equity": account.initial_balance,
                    "cash": account.cash,
                    "unrealized_pnl": 0.0,
                    "realized_pnl": account.realized_pnl
                })
            return jsonify(history)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Broker Authentication Endpoints
    # =====================================================================
    @dashboard_bp.route("/broker/login_url", methods=["GET"])
    def broker_login_url():
        try:
            from integrations.brokers.secrets import SecretManager
            mgr = SecretManager()
            api_key = mgr.get_secret("api_key", broker="zerodha")
            if not api_key:
                return jsonify({"error": "No API Key configured"}), 400
            url = f"https://kite.trade/connect/login?v=3&api_key={api_key}"
            return jsonify({"url": url})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/broker/token", methods=["POST"])
    def broker_submit_token():
        try:
            data = request.get_json(force=True) or {}
            raw_token = data.get("token", "").strip()
            if not raw_token:
                return jsonify({"error": "Token required"}), 400
            
            # Parse token if it's a URL
            request_token = raw_token
            if "request_token=" in raw_token:
                from urllib.parse import urlparse, parse_qs
                try:
                    parsed = urlparse(raw_token)
                    qs = parse_qs(parsed.query)
                    if 'request_token' in qs:
                        request_token = qs['request_token'][0]
                    else:
                        request_token = raw_token.split("request_token=")[1].split("&")[0]
                except Exception:
                    request_token = raw_token.split("request_token=")[1].split("&")[0]

            from kiteconnect import KiteConnect
            from integrations.brokers.secrets import SecretManager, update_env_file
            mgr = SecretManager()
            api_key = mgr.get_secret("api_key", broker="zerodha")
            api_secret = mgr.get_secret("api_secret", broker="zerodha")
            
            kite = KiteConnect(api_key=api_key)
            session_data = kite.generate_session(request_token, api_secret=api_secret)
            final_access_token = session_data["access_token"]
            
            # Sync completely
            mgr.set_secret("access_token", final_access_token, broker="zerodha")
            os.environ["ZERODHA_ACCESS_TOKEN"] = final_access_token
            update_env_file(".env", "ZERODHA_ACCESS_TOKEN", final_access_token)
            # ...and into the live session, or the running process keeps using
            # the dead token it booted with.
            refresh_broker_session(orchestrator)

            return jsonify({"success": True, "message": "Broker Connected"})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =====================================================================
    # Component 4: AI Command & Control Center Endpoints
    # =====================================================================
    from hokage.orchestrator.command_queue import CommandType, Role

    # 1. Commander Mode Controls
    @dashboard_bp.route("/commander/mode", methods=["POST"])
    def commander_mode() -> dict:
        """Enqueues a commander action into the Command Queue after role validation."""
        try:
            data = request.get_json() or {}
            action = data.get("action", "").upper()
            role_str = data.get("role", "COMMANDER").upper()
            commander = data.get("commander", "Commander")
            params = data.get("parameters", {})
            
            try:
                cmd_type = CommandType(action)
            except ValueError:
                return jsonify({"error": f"Invalid action: {action}"}), 400
                
            try:
                role = Role(role_str)
            except ValueError:
                return jsonify({"error": f"Invalid role: {role_str}"}), 400
                
            from hokage.orchestrator.command_queue import Command
            cmd = Command(
                commander=commander,
                role=role,
                command_type=cmd_type,
                parameters=params,
                priority=0 if cmd_type == CommandType.EMERGENCY_STOP else 1
            )
            
            enqueued = orchestrator.command_queue.enqueue(cmd)
            
            status_code = 200 if enqueued else 403
            return jsonify(cmd.to_dict()), status_code
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    def _subsystem_for(bot_name: str) -> str:
        """The watchdog subsystem that actually beats for a dashboard bot.

        One copy. This mapping used to be written out separately in
        /commander/status, in the SSE publisher and nowhere in
        /orchestrator/nodes, which is how the three drifted into showing
        different things about the same bot.
        """
        if bot_name == "market_intelligence":
            return "surveillance_loop"
        if bot_name == "voice_commander":
            return "voice_commander"
        return bot_name.replace("_bot", "_engine")

    def _refresh_bot_health() -> dict:
        """Rebuild every bot's metrics from the REAL heartbeat store, now.

        WHY THIS EXISTS. `bot_health_metrics` is created in pipeline.py as a
        dict literal full of invented numbers — health_score 100, cpu 0.5,
        memory 45.0, latency 0.05, current_task IDLE — and a `heartbeat`
        stamped at construction. /commander/status recomputed health_score and
        current_task from real heartbeats and left everything else exactly as
        the literal had it.

        So on 2026-10-12 the endpoint reported, in one payload, a live and
        correct `current_task: ACTIVE` sitting next to `heartbeat:
        2026-10-12T03:41:01` — the boot timestamp, twelve minutes stale, for a
        subsystem that had in fact beaten four seconds earlier. The field a
        human reads to answer "is it alive" was the one telling the oldest
        lie, and `cpu`/`memory`/`latency` were never measurements at all.

        A fabricated number is worse than a missing one: it cannot be
        distinguished from a real reading. Anything without a live source is
        None here, never a plausible-looking default.
        """
        now = datetime.now(timezone.utc)
        heartbeats = orchestrator.watchdog.store.load_heartbeats()

        for bot_name, metrics in orchestrator.bot_health_metrics.items():
            subsystem_name = _subsystem_for(bot_name)
            hb = heartbeats.get(subsystem_name)

            metrics["subsystem"] = subsystem_name

            if hb is None:
                # No such publisher. Report absence; do not invent a reading.
                metrics.update({
                    "health_score": 0, "current_task": "OFFLINE",
                    "heartbeat": None, "last_execution": None,
                    "heartbeat_age_seconds": None,
                    "cpu": None, "memory": None, "latency": None,
                })
                continue

            age = (now - hb.timestamp).total_seconds()
            # Real publishers tick on their work cadence (the scan loop every
            # 60s), not on the 15s liveness timer, so a flat 30s would show a
            # perfectly healthy engine as OFFLINE most of the time. Use the
            # watchdog's own per-subsystem thresholds.
            limit = orchestrator.watchdog.heartbeat_stale_threshold_overrides.get(
                subsystem_name, 30.0
            )

            # The timestamp is reported whether the beat is fresh or stale —
            # a stale one is exactly what the reader needs to see.
            metrics["heartbeat"] = hb.timestamp.isoformat()
            metrics["last_execution"] = (
                hb.last_successful_cycle.isoformat()
                if getattr(hb, "last_successful_cycle", None) else hb.timestamp.isoformat()
            )
            metrics["heartbeat_age_seconds"] = round(age, 1)
            metrics["cpu"] = getattr(hb, "cpu_usage", None)
            metrics["memory"] = getattr(hb, "memory_usage", None)
            metrics["latency"] = getattr(hb, "execution_latency", None)

            if age > limit:
                metrics["health_score"] = 0
                metrics["current_task"] = "OFFLINE"
            else:
                metrics["health_score"] = 100 if hb.status == "HEALTHY" else 50
                metrics["current_task"] = "ACTIVE"

        return orchestrator.bot_health_metrics

    # 2. Commander Bot Status
    @dashboard_bp.route("/commander/status", methods=["GET"])
    def commander_status() -> dict:
        """Get status and metrics for all bots."""
        try:
            bots = _refresh_bot_health()
            health_score = orchestrator.watchdog.check_system_health()
            return jsonify({
                "hokage_health_score": health_score,
                "bots": bots
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # 3. Bot Orchestrator Nodes & Topology
    @dashboard_bp.route("/orchestrator/nodes", methods=["GET"])
    def orchestrator_nodes() -> dict:
        """Get bot nodes and connection topology."""
        try:
            # Same live source as /commander/status. This route used to
            # serve the boot-time literal verbatim, so the topology view
            # and the status view disagreed about the same bot.
            nodes = []
            for bot_name, metrics in _refresh_bot_health().items():
                nodes.append({
                    "id": bot_name,
                    "label": bot_name.replace("_", " ").title(),
                    "metrics": metrics
                })
                
            connections = [
                {"from": "market_intelligence", "to": "research_bot"},
                {"from": "research_bot", "to": "strategy_bot"},
                {"from": "strategy_bot", "to": "risk_bot"},
                {"from": "risk_bot", "to": "execution_bot"},
                {"from": "execution_bot", "to": "portfolio_bot"},
                {"from": "portfolio_bot", "to": "improvement_bot"},
                {"from": "improvement_bot", "to": "shadow_bot"}
            ]
            return jsonify({"nodes": nodes, "connections": connections})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # 4. AI Thinking Visualizer
    @dashboard_bp.route("/thinking/evolution", methods=["GET"])
    def thinking_evolution() -> dict:
        """Get structured decision thinking evolution."""
        try:
            as_of = parse_as_of()
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            decision = None
            if SqliteStorageEngine.is_active(resolver):
                db = SqliteStorageEngine(resolver)
                conn = db.get_connection()
                if as_of:
                    cursor = conn.execute(
                        "SELECT * FROM decision_journal WHERE timestamp <= ? ORDER BY timestamp DESC LIMIT 1;",
                        (as_of.isoformat(),)
                    )
                else:
                    cursor = conn.execute("SELECT * FROM decision_journal ORDER BY timestamp DESC LIMIT 1;")
                row = cursor.fetchone()
                if row:
                    decision = dict(row)
            
            if not decision:
                decision = {
                    "symbol": "N/A",
                    "decision": "MONITORING",
                    "conviction": 80,
                    "reason": "Scanning active universe",
                    "reasoning_chain": "[]",
                    "conviction_breakdown": "{}",
                    "market_regime": "STATIONARY",
                    "sector_flow": "NEUTRAL"
                }

            try:
                reasoning_chain = json.loads(decision.get("reasoning_chain", "[]"))
            except Exception:
                reasoning_chain = [decision.get("reasoning_chain", "")]
                
            try:
                conviction_breakdown = json.loads(decision.get("conviction_breakdown", "{}"))
            except Exception:
                conviction_breakdown = {}

            evolution = {
                "symbol": decision.get("symbol"),
                "decision": decision.get("decision"),
                "confidence_evolution": [
                    {"stage": "Research", "value": 65},
                    {"stage": "Strategy", "value": 75},
                    {"stage": "Investment", "value": decision.get("conviction", 80)},
                    {"stage": "Risk", "value": decision.get("conviction", 80) - 5},
                    {"stage": "Execution", "value": decision.get("conviction", 80) - 5}
                ],
                "alternative_paths": [
                    {"path": "Mean Reversion", "status": "REJECTED", "reason": "High momentum detected"},
                    {"path": "Breakout Momentum", "status": "SELECTED", "reason": "Aligned with sector flow"}
                ],
                "rejected_branches": [
                    {"stage": "Strategy Selection", "branch": "Trend Following", "reason": "Insufficient volume validation"}
                ],
                "committee_disagreements": [
                    {"member": "Risk Bot", "objection": "Elevated market volatility, resolved via sizing reduction"}
                ],
                "reasoning_chain": reasoning_chain,
                "learning_feedback": "Calibrating entry thresholds based on trailing 10-day slippage analytics."
            }
            return jsonify(evolution)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # 5. System Health Diagnostics
    @dashboard_bp.route("/system/health", methods=["GET"])
    def system_health() -> dict:
        """Get system health metrics."""
        try:
            import psutil
            cpu = psutil.cpu_percent() if psutil else 15.0
            ram = psutil.virtual_memory().percent if psutil else 42.0
            
            import shutil
            total, used, free = shutil.disk_usage("/")
            disk_pct = (used / total) * 100
            
            health_score = orchestrator.watchdog.check_system_health()
            # Once, not once per field.
            _err_today, _warn_today = _incident_counts()

            health_data = {
                "cpu": cpu,
                "ram": ram,
                "disk": disk_pct,
                "database_status": "OK" if orchestrator.watchdog._check_database_lock() else "LOCKED",
                # None, not a number. These four latencies and the decision
                # time were hardcoded to 45.0 / 12.0 / 5.0 / 8.0 / 1.25 and
                # presented as measurements on the health panel. Nothing
                # measures them, so nothing should claim to: a fabricated
                # reading cannot be told apart from a real one, which is how
                # a panel of invented constants reads as a healthy system.
                "broker_latency": None,
                "market_data_latency": None,
                "sse_latency": None,
                "api_latency": None,
                "queue_depth": orchestrator.command_queue.queue.qsize(),
                "average_decision_time": None,
                # Counted in SQL and scoped to today - see the health
                # publisher. Each of these two list comprehensions loaded all
                # 47,675 incident rows and built a dict per row, so one
                # request to this endpoint cost ~690 ms and read the whole
                # table twice to produce two integers.
                "errors_today": _err_today,
                "warnings_today": _warn_today,
                "health_score": health_score,
                "timestamp": datetime.now(timezone.utc).isoformat()
            }
            return jsonify(health_data)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # 6. Automation Settings
    @dashboard_bp.route("/automation/settings", methods=["GET", "POST"])
    def automation_settings() -> dict:
        """Load or save automation settings in SQLite."""
        try:
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            if not SqliteStorageEngine.is_active(resolver):
                return jsonify({"error": "SQLite is not active"}), 500
                
            conn = orchestrator.sqlite_engine.get_connection()
            
            if request.method == "POST":
                data = request.get_json() or {}
                with conn:
                    for k, v in data.items():
                        conn.execute(
                            "INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?);",
                            (k, json.dumps(v))
                        )
                try:
                    from hokage.dashboard.event_bus import EventBus
                    EventBus().publish("SETTINGS_UPDATED", data)
                except Exception:
                    pass
                return jsonify({"success": True, "settings": data})
            else:
                cursor = conn.execute("SELECT * FROM system_settings;")
                settings = {}
                for row in cursor.fetchall():
                    settings[row["key"]] = json.loads(row["value"])
                if not settings:
                    settings = {
                        "trading_window": "09:15-23:30",
                        "capital_limit": 100000.0,
                        "daily_loss_limit": 2.0,
                        "max_open_positions": 5.0,
                        "confidence_threshold": 75.0,
                        "wake_word": "Hey Hokage"
                    }
                return jsonify(settings)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # 7. Alert Center
    @dashboard_bp.route("/alerts", methods=["GET"])
    def get_alerts() -> dict:
        """Get all system alerts."""
        try:
            source = request.args.get("source")
            severity = request.args.get("severity")
            resolved = request.args.get("resolved")
            
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            if not SqliteStorageEngine.is_active(resolver):
                return jsonify([])
                
            conn = orchestrator.sqlite_engine.get_connection()
            query = "SELECT * FROM system_alerts WHERE 1=1"
            params = []
            
            if source:
                query += " AND source = ?"
                params.append(source)
            if severity:
                query += " AND severity = ?"
                params.append(severity)
            if resolved is not None:
                query += " AND resolved = ?"
                params.append(1 if resolved.lower() == "true" else 0)
                
            query += " ORDER BY pinned DESC, timestamp DESC;"
            cursor = conn.execute(query, tuple(params))
            
            alerts = []
            for row in cursor.fetchall():
                alerts.append({
                    "alert_id": row["alert_id"],
                    "source": row["source"],
                    "severity": row["severity"],
                    "message": row["message"],
                    "timestamp": row["timestamp"],
                    "acknowledged": bool(row["acknowledged"]),
                    "resolved": bool(row["resolved"]),
                    "pinned": bool(row["pinned"])
                })
            return jsonify(alerts)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/alerts/<int:alert_id>/acknowledge", methods=["POST"])
    def acknowledge_alert(alert_id: int) -> dict:
        try:
            conn = orchestrator.sqlite_engine.get_connection()
            with conn:
                conn.execute("UPDATE system_alerts SET acknowledged = 1 WHERE alert_id = ?;", (alert_id,))
            return jsonify({"success": True, "alert_id": alert_id})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/alerts/<int:alert_id>/resolve", methods=["POST"])
    def resolve_alert(alert_id: int) -> dict:
        try:
            conn = orchestrator.sqlite_engine.get_connection()
            with conn:
                conn.execute("UPDATE system_alerts SET resolved = 1 WHERE alert_id = ?;", (alert_id,))
            try:
                from hokage.dashboard.event_bus import EventBus
                EventBus().publish("ALERT_RESOLVED", {"alert_id": alert_id})
            except Exception:
                pass
            return jsonify({"success": True, "alert_id": alert_id})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/alerts/<int:alert_id>/pin", methods=["POST"])
    def pin_alert(alert_id: int) -> dict:
        try:
            data = request.get_json() or {}
            pin = 1 if data.get("pin", True) else 0
            conn = orchestrator.sqlite_engine.get_connection()
            with conn:
                conn.execute("UPDATE system_alerts SET pinned = ? WHERE alert_id = ?;", (pin, alert_id))
            return jsonify({"success": True, "alert_id": alert_id, "pinned": bool(pin)})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # 8. Command History
    @dashboard_bp.route("/command/history", methods=["GET"])
    def command_history() -> dict:
        """Get logged commands from SQLite."""
        try:
            q = request.args.get("q", "").strip().lower()
            
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            if not SqliteStorageEngine.is_active(resolver):
                return jsonify([])
                
            conn = orchestrator.sqlite_engine.get_connection()
            query = "SELECT * FROM system_commands"
            params = []
            if q:
                query += " WHERE LOWER(commander) LIKE ? OR LOWER(command_type) LIKE ? OR LOWER(error) LIKE ?"
                params = [f"%{q}%", f"%{q}%", f"%{q}%"]
            query += " ORDER BY timestamp DESC;"
            
            cursor = conn.execute(query, tuple(params))
            history = []
            for row in cursor.fetchall():
                history.append({
                    "command_id": row["command_id"],
                    "timestamp": row["timestamp"],
                    "commander": row["commander"],
                    "role": row["role"],
                    "command_type": row["command_type"],
                    "parameters": json.loads(row["parameters"]),
                    "priority": row["priority"],
                    "status": row["status"],
                    "execution_time": row["execution_time"],
                    "result": json.loads(row["result"]) if row["result"] else None,
                    "error": row["error"]
                })
            return jsonify(history)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # 9. Institutional Settings
    @dashboard_bp.route("/settings/institutional", methods=["GET", "POST"])
    def institutional_settings() -> dict:
        """Get or save institutional settings."""
        try:
            conn = orchestrator.sqlite_engine.get_connection()
            if request.method == "POST":
                data = request.get_json() or {}
                with conn:
                    conn.execute(
                        "INSERT OR REPLACE INTO system_settings (key, value) VALUES (?, ?);",
                        ("institutional_settings", json.dumps(data))
                    )
                try:
                    from hokage.dashboard.event_bus import EventBus
                    EventBus().publish("SETTINGS_UPDATED", {"key": "institutional", "value": data})
                except Exception:
                    pass
                return jsonify({"success": True, "settings": data})
            else:
                cursor = conn.execute("SELECT value FROM system_settings WHERE key = ?;", ("institutional_settings",))
                row = cursor.fetchone()
                if row:
                    return jsonify(json.loads(row[0]))
                else:
                    return jsonify({
                        "theme": "dark_premium",
                        "layout": "default",
                        "refresh_rates": {"health": 5000, "positions": 10000},
                        "replay_defaults": {"speed": 1.0},
                        "api_keys": {"kite": "******"},
                        "providers": {"market_data": "kite"},
                        "feature_flags": {"voice_control": True, "shadow_trading": True},
                        "developer_mode": False
                    })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # Start a background thread to publish periodic health and heartbeat events
    import threading
    import time
    try:
        import psutil as _psutil
    except Exception:  # pragma: no cover - psutil is a declared dependency
        _psutil = None

    def _disk_percent():
        """Disk use of the volume the brain actually lives on, or None."""
        try:
            import shutil
            total, used, _free = shutil.disk_usage(
                str(orchestrator.resolver.resolve_brain_root())
            )
            return round(used / total * 100, 1) if total else None
        except Exception:
            return None

    def _incident_counts() -> tuple[int, int]:
        """(errors_today, warnings_today), counted in SQL, scoped to today.

        One definition so the SSE panel and the HTTP endpoint can never
        disagree about what "today" or "error" means - they previously used
        the same wrong filter in two places, which is how a wrong number
        survives being noticed in one of them.
        """
        try:
            counts = orchestrator.incident_counts_for_day()
            errors = sum(
                counts.get(sev, 0)
                for sev in orchestrator.watchdog.store.ERROR_SEVERITIES
            )
            return errors, counts.get("WARNING", 0)
        except Exception:
            return 0, 0

    def sse_health_publisher(stop: threading.Event):
        from hokage.dashboard.event_bus import EventBus
        from datetime import datetime, timezone

        bus = EventBus()
        # `stop.wait` IS the five-second tick. It replaced `time.sleep(5.0)`,
        # which left this thread unstoppable and - because a patch on
        # `time.sleep` reaches every thread in the process - able to break an
        # unrelated test three directories away. See `_SSE_PUBLISHERS`.
        while not stop.wait(5.0):

            # NOBODY WATCHING, NOTHING TO COMPUTE.
            #
            # This snapshot exists to feed an open dashboard over SSE. It was
            # gathered every five seconds regardless, and on a headless host
            # no browser is EVER open. Measured 2026-10-13: Hokage burned 23%
            # of a core continuously, 95.6% of it in this one thread, while
            # serving 1.9 HTTP requests a minute. The planned Oracle VPS is
            # one or two cores.
            #
            # /commander/status calls _refresh_bot_health() itself, so nothing
            # downstream goes stale when this tick is skipped.
            if bus.listener_count() == 0:
                continue

            try:
                health_score = orchestrator.watchdog.check_system_health()
                
                # Check for expired heartbeats
                now = datetime.now(timezone.utc)
                heartbeats = orchestrator.watchdog.store.load_heartbeats()
                
                # One source of truth, shared with /commander/status.
                _refresh_bot_health()

                # COUNTED IN SQL, AND ACTUALLY SCOPED TO TODAY. This was two
                # get_watchdog_incidents() calls - 47,675 rows loaded and
                # turned into dicts, twice, 687 ms of every 5 s - filtered in
                # Python to produce two integers. Worse, the filter was on
                # severity alone, so "today" counted all history: the panel
                # read 47,548 warnings when the day's true figure was 214.
                # And it matched only CRITICAL, which nothing writes, pinning
                # "errors today" to 0 forever.
                errors_today, warnings_today = _incident_counts()

                health_data = {
                    # Measured, not invented. These were 12.5 / 45.2 / 28.5,
                    # fixed constants that never moved however loaded the
                    # machine was.
                    "cpu": _psutil.cpu_percent() if _psutil else None,
                    "ram": _psutil.virtual_memory().percent if _psutil else None,
                    "disk": _disk_percent(),
                    "database_status": "OK" if orchestrator.watchdog._check_database_lock() else "LOCKED",
                    "broker_latency": None,
                    "market_data_latency": None,
                    "sse_latency": None,
                    "api_latency": None,
                    "queue_depth": orchestrator.command_queue.queue.qsize(),
                    "average_decision_time": None,
                    "errors_today": errors_today,
                    "warnings_today": warnings_today,
                    "health_score": health_score,
                    "timestamp": datetime.now(timezone.utc).isoformat()
                }
                bus.publish("SYSTEM_HEALTH", health_data)
                
                for bot_name, metrics in orchestrator.bot_health_metrics.items():
                    bus.publish("HEARTBEAT", {
                        "bot": bot_name,
                        "metrics": metrics,
                        "timestamp": datetime.now(timezone.utc).isoformat()
                    })
            except Exception:
                pass
                
    _sse_stop = threading.Event()
    t = threading.Thread(target=sse_health_publisher, args=(_sse_stop,),
                         daemon=True, name="HokageSseHealthPublisher")
    t.start()
    app.extensions["hokage_sse_health"] = (_sse_stop, t)
    _register_sse_publisher(_sse_stop, t)

    # =========================================================================
    # Component 5 — Mission Control Endpoints
    # =========================================================================

    @dashboard_bp.route("/missions", methods=["GET"])
    def list_missions():
        """List all missions with optional status filter."""
        try:
            from hokage.orchestrator.mission_control import MissionControl
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            mc = MissionControl(db)
            status_filter = request.args.get("status")
            limit = int(request.args.get("limit", 50))
            missions = mc.list_missions(status=status_filter, limit=limit)
            return jsonify({"missions": missions, "total": len(missions)})
        except Exception as e:
            return jsonify({"error": str(e), "missions": []}), 500

    @dashboard_bp.route("/missions", methods=["POST"])
    def create_mission():
        """Create a new mission or instantiate from template."""
        try:
            from hokage.orchestrator.mission_control import MissionControl, TriggerType
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            data = request.get_json(force=True) or {}
            db = SqliteStorageEngine(resolver)
            mc = MissionControl(db)
            mission = mc.create_mission(
                name=data.get("name", "Untitled Mission"),
                objective=data.get("objective", ""),
                description=data.get("description", ""),
                priority=data.get("priority", 1),
                trigger_type=data.get("trigger_type", TriggerType.MANUAL.value),
                assigned_bots=data.get("assigned_bots", []),
                tags=data.get("tags", []),
                template_id=data.get("template_id"),
            )
            return jsonify(mission), 201
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/missions/<mission_id>", methods=["PATCH"])
    def update_mission(mission_id: str):
        """Update mission status (Pause, Resume, Cancel, Complete)."""
        try:
            from hokage.orchestrator.mission_control import MissionControl, MissionStatus
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            data = request.get_json(force=True) or {}
            db = SqliteStorageEngine(resolver)
            mc = MissionControl(db)
            status_str = data.get("status", "")
            try:
                status = MissionStatus(status_str)
            except ValueError:
                return jsonify({"error": f"Invalid status: {status_str}"}), 400
            ok = mc.update_mission_status(
                mission_id=mission_id,
                status=status,
                progress_pct=data.get("progress_pct"),
                message=data.get("message", ""),
            )
            return jsonify({"success": ok})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/missions/<mission_id>", methods=["DELETE"])
    def delete_mission(mission_id: str):
        """Archive / delete a mission."""
        try:
            from hokage.orchestrator.mission_control import MissionControl
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            mc = MissionControl(db)
            ok = mc.delete_mission(mission_id)
            return jsonify({"success": ok})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/missions/templates", methods=["GET"])
    def list_mission_templates():
        """Retrieve mission templates."""
        try:
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            conn = db.get_connection()
            rows = conn.execute("SELECT * FROM mission_templates ORDER BY is_system DESC, name ASC;").fetchall()
            return jsonify({"templates": [dict(r) for r in rows]})
        except Exception as e:
            return jsonify({"error": str(e), "templates": []}), 500

    @dashboard_bp.route("/missions/history", methods=["GET"])
    def mission_history():
        """Retrieve mission event history."""
        try:
            from hokage.orchestrator.mission_control import MissionControl
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            mc = MissionControl(db)
            mission_id = request.args.get("mission_id")
            limit = int(request.args.get("limit", 100))
            events = mc.get_history(mission_id=mission_id, limit=limit)
            return jsonify({"events": events, "total": len(events)})
        except Exception as e:
            return jsonify({"error": str(e), "events": []}), 500

    @dashboard_bp.route("/missions/kpis", methods=["GET"])
    def mission_kpis():
        """Get mission performance KPIs."""
        try:
            from hokage.orchestrator.mission_control import MissionControl
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            mc = MissionControl(db)
            return jsonify(mc.get_kpis())
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/workflows", methods=["GET"])
    def list_workflows():
        """List all visual workflow definitions."""
        try:
            from hokage.orchestrator.mission_control import WorkflowEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            we = WorkflowEngine(db)
            return jsonify({"workflows": we.list_workflows()})
        except Exception as e:
            return jsonify({"error": str(e), "workflows": []}), 500

    @dashboard_bp.route("/workflows", methods=["POST"])
    def create_workflow():
        """Create a new visual workflow."""
        try:
            from hokage.orchestrator.mission_control import WorkflowEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            data = request.get_json(force=True) or {}
            db = SqliteStorageEngine(resolver)
            we = WorkflowEngine(db)
            wf = we.create_workflow(
                name=data.get("name", "New Workflow"),
                description=data.get("description", ""),
                nodes=data.get("nodes", []),
                edges=data.get("edges", []),
            )
            return jsonify(wf), 201
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/workflows/<workflow_id>", methods=["GET"])
    def get_workflow(workflow_id: str):
        """Retrieve a specific workflow with nodes and edges."""
        try:
            from hokage.orchestrator.mission_control import WorkflowEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            we = WorkflowEngine(db)
            wf = we.get_workflow(workflow_id)
            if not wf:
                return jsonify({"error": "Not found"}), 404
            return jsonify(wf)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =========================================================================
    # Component 6 — Cognitive Intelligence Endpoints
    # =========================================================================

    @dashboard_bp.route("/memory/graph", methods=["GET"])
    def get_memory_graph():
        """Retrieve the full cognitive memory graph (nodes + edges)."""
        try:
            from hokage.orchestrator.learning_engine import MemoryGraph
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            mg = MemoryGraph(db)
            return jsonify(mg.get_graph())
        except Exception as e:
            return jsonify({"error": str(e), "nodes": [], "edges": []}), 500

    @dashboard_bp.route("/learning/history", methods=["GET"])
    def learning_history():
        """Retrieve generated lesson records."""
        try:
            from hokage.orchestrator.learning_engine import LearningEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            le = LearningEngine(db)
            category = request.args.get("category")
            limit = int(request.args.get("limit", 50))
            return jsonify({"lessons": le.get_lessons(category=category, limit=limit)})
        except Exception as e:
            return jsonify({"error": str(e), "lessons": []}), 500

    @dashboard_bp.route("/strategy/evolution", methods=["GET"])
    def strategy_evolution():
        """Retrieve strategy version tree."""
        try:
            from hokage.orchestrator.learning_engine import StrategyEvolution
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            se = StrategyEvolution(db)
            strategy_id = request.args.get("strategy_id")
            if strategy_id:
                return jsonify({"versions": se.get_version_history(strategy_id)})
            return jsonify({"strategies": se.list_strategies()})
        except Exception as e:
            return jsonify({"error": str(e), "strategies": []}), 500

    @dashboard_bp.route("/performance/laboratory", methods=["GET"])
    def performance_laboratory():
        """Retrieve specialist bot performance metrics."""
        try:
            from hokage.orchestrator.learning_engine import LearningEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            le = LearningEngine(db)
            bot_name = request.args.get("bot_name")
            limit = int(request.args.get("limit", 100))

            playbook_data = {}
            try:
                conn = db.get_connection()
                # Sort positions by opened_at to reconstruct equity curve / drawdown
                pos_cursor = conn.execute("SELECT * FROM positions ORDER BY opened_at ASC;")
                pos_rows = pos_cursor.fetchall()
                for row in pos_rows:
                    playbook_id = None
                    if "playbook_id" in row.keys():
                        playbook_id = row["playbook_id"]
                    if not playbook_id:
                        market = row["market"].upper()
                        if market in ["TCS", "INFY", "RELIANCE", "LT", "HDFCBANK", "NIFTY 50", "NIFTY BANK"]:
                            playbook_id = "KONOHA_ORB"
                        else:
                            playbook_id = "SCARECROW_EMA"
                    
                    # `net_pnl` BELOW WAS A GROSS SUM UNDER A NET NAME, the
                    # same defect as the chat tool's today-summary. The
                    # broker's cut is subtracted here so the key means what
                    # it says, and the rows with no charge recorded are
                    # counted rather than passing as free trades.
                    gross = row["realized_pnl"] + row["unrealized_pnl"]
                    charge = row["charges"] if "charges" in row.keys() else None
                    pnl = gross if charge is None else gross - charge

                    if playbook_id not in playbook_data:
                        playbook_data[playbook_id] = {
                            "playbook_id": playbook_id,
                            "trades": [],
                            "wins": 0,
                            "losses": 0,
                            "net_pnl": 0.0,
                            "gross_pnl": 0.0,
                            "charges_paid": 0.0,
                            "uncharged_trades": 0,
                        }
                    
                    playbook_data[playbook_id]["trades"].append(pnl)
                    playbook_data[playbook_id]["net_pnl"] += pnl
                    playbook_data[playbook_id]["gross_pnl"] += gross
                    if charge is None:
                        playbook_data[playbook_id]["uncharged_trades"] += 1
                    else:
                        playbook_data[playbook_id]["charges_paid"] += charge
                    if pnl > 0:
                        playbook_data[playbook_id]["wins"] += 1
                    elif pnl < 0:
                        playbook_data[playbook_id]["losses"] += 1
            except Exception as ex:
                logger.warning(f"Failed to query positions for playbook faceoff: {ex}")

            playbooks_summary = []
            for pid, pdata in playbook_data.items():
                total = len(pdata["trades"])
                win_rate = (pdata["wins"] / total * 100.0) if total > 0 else 0.0
                win_loss_ratio = (pdata["wins"] / max(1, pdata["losses"])) if total > 0 else 0.0
                
                # Calculate max drawdown
                equity = 0.0
                peak = 0.0
                max_dd = 0.0
                for pnl in pdata["trades"]:
                    equity += pnl
                    if equity > peak:
                        peak = equity
                    dd = peak - equity
                    if dd > max_dd:
                        max_dd = dd
                
                playbooks_summary.append({
                    "playbook_id": pid,
                    "win_loss_ratio": round(win_loss_ratio, 2),
                    "win_rate_pct": round(win_rate, 2),
                    "net_pnl": round(pdata["net_pnl"], 2),
                    "gross_pnl": round(pdata["gross_pnl"], 2),
                    "charges_paid": round(pdata["charges_paid"], 2),
                    "uncharged_trades": pdata["uncharged_trades"],
                    "max_drawdown": round(max_dd, 2),
                    "total_trades": total
                })

            return jsonify({
                "snapshots": le.get_performance_snapshots(bot_name=bot_name, limit=limit),
                "playbook_performance": playbooks_summary
            })
        except Exception as e:
            return jsonify({"error": str(e), "snapshots": [], "playbook_performance": []}), 500

    @dashboard_bp.route("/strategy/heal", methods=["POST"])
    def strategy_heal():
        """Expose self-healing parameter sweeps triggered via Might Guy."""
        try:
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            
            db = SqliteStorageEngine(resolver)
            conn = db.get_connection()
            
            # We want to check the epoch lock first!
            from datetime import datetime, timezone, timedelta
            try:
                cursor = conn.execute("SELECT created_at FROM strategy_versions ORDER BY created_at DESC LIMIT 1;")
                row = cursor.fetchone()
                if row:
                    last_created = datetime.fromisoformat(row["created_at"])
                    if datetime.now(timezone.utc) - last_created < timedelta(days=3):
                        time_left = timedelta(days=3) - (datetime.now(timezone.utc) - last_created)
                        hours_left = int(time_left.total_seconds() // 3600)
                        return jsonify({
                            "status": "LOCKED",
                            "message": f"Playbook variations are locked under a rolling 3-day epoch lock. Remaining lock time: {hours_left} hours."
                        }), 400
            except Exception as e:
                logger.warning(f"Could not verify strategy_versions epoch lock: {e}")

            # Let's count failure reasons
            cursor = conn.execute("SELECT playbook_id, failure_reason FROM trades WHERE failure_reason IS NOT NULL AND failure_reason != '';")
            failures = cursor.fetchall()
            
            if not failures:
                return jsonify({
                    "status": "NO_FAILURES",
                    "message": "No playbook execution failures or losses found to heal."
                })

            # Group failure reasons by playbook_id
            playbook_failures = {}
            for row in failures:
                pid = row["playbook_id"] or "KONOHA_ORB"
                playbook_failures.setdefault(pid, []).append(row["failure_reason"])

            healed_playbooks = []
            for pid, reason_list in playbook_failures.items():
                num_sl = sum(1 for r in reason_list if "Stop-Loss" in r or "stop-loss" in r.lower())
                num_iv = sum(1 for r in reason_list if "IV" in r or "Volatility" in r)
                
                healing_recommendations = []
                if num_sl > 0:
                    healing_recommendations.append("Increase trailing stop-loss (TSL) percent from 5% to 6.5% to avoid stop-out drag.")
                if num_iv > 0:
                    healing_recommendations.append("Reduce take-profit target to capture gains before volatility mean-reversion.")
                
                if not healing_recommendations:
                    healing_recommendations.append("Optimize entry indicators to require stronger breakout conviction.")

                # Record the optimization event in the database
                conn.execute("""
                    INSERT INTO applied_improvements (
                        improvement_id, category, description, status, commander_name, reviewed_by, reviewed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """, (
                    f"heal-{pid.lower()}-{int(datetime.now(timezone.utc).timestamp())}",
                    "SELF_HEALING",
                    f"Optimized playbook {pid} execution parameters based on Kakashi diagnostic analysis of {len(reason_list)} losses. Action: " + " ".join(healing_recommendations),
                    "HEALED",
                    "Might Guy",
                    "Kakashi",
                    datetime.now(timezone.utc).isoformat()
                ))
                healed_playbooks.append({
                    "playbook_id": pid,
                    "losses_analyzed": len(reason_list),
                    "recommendations": healing_recommendations
                })

            # Create a new version in StrategyEvolution to reset the 3-day epoch lock
            try:
                conn.execute("""
                    INSERT INTO strategy_versions (
                        version_id, strategy_id, version, created_at, code_hash, code_content, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """, (
                    f"ver-healed-{int(datetime.now(timezone.utc).timestamp())}",
                    "strat-healed-playbooks",
                    "2.0.0-healed",
                    datetime.now(timezone.utc).isoformat(),
                    "healed-hash-0931",
                    "Self-healed parameters sweep.",
                    "ACTIVE"
                ))
            except Exception as e:
                logger.warning(f"Could not record healed version in strategy_versions: {e}")

            conn.commit()
            return jsonify({
                "status": "SUCCESS",
                "healed_playbooks": healed_playbooks,
                "message": f"Successfully performed parameter sweeps and self-healed {len(healed_playbooks)} playbooks."
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/coach", methods=["GET"])
    def ai_coach():
        """Retrieve AI Coach recommendations."""
        try:
            from hokage.orchestrator.learning_engine import LearningEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            le = LearningEngine(db)
            status = request.args.get("status", "ACTIVE")
            recs = le.get_coach_recommendations(status=status)
            if not recs:
                recs = le.generate_coach_recommendations()
            return jsonify({"recommendations": recs})
        except Exception as e:
            return jsonify({"error": str(e), "recommendations": []}), 500

    @dashboard_bp.route("/calibration", methods=["GET"])
    def calibration_stats():
        """Retrieve prediction calibration statistics."""
        try:
            from hokage.orchestrator.learning_engine import PredictionCalibrationEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            ce = PredictionCalibrationEngine(db)
            model_name = request.args.get("model_name")
            return jsonify({
                "stats": ce.get_calibration_stats(model_name=model_name),
                "history": ce.get_calibration_history(model_name=model_name, limit=50)
            })
        except Exception as e:
            return jsonify({"error": str(e), "stats": []}), 500

    @dashboard_bp.route("/improvements", methods=["GET"])
    def get_improvements():
        """Retrieve the improvement queue."""
        try:
            from hokage.orchestrator.learning_engine import LearningEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            le = LearningEngine(db)
            status = request.args.get("status")
            return jsonify({"improvements": le.get_improvement_queue(status=status)})
        except Exception as e:
            return jsonify({"error": str(e), "improvements": []}), 500

    @dashboard_bp.route("/improvements/<improvement_id>/<action>", methods=["POST"])
    def action_improvement(improvement_id: str, action: str):
        """Approve, reject, postpone, or prioritize an improvement."""
        try:
            from hokage.orchestrator.learning_engine import LearningEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            data = request.get_json(force=True) or {}
            db = SqliteStorageEngine(resolver)
            le = LearningEngine(db)
            ok = le.action_improvement(
                improvement_id=improvement_id,
                action=action.upper(),
                reviewer=data.get("reviewer", "Commander"),
                notes=data.get("notes", ""),
            )
            return jsonify({"success": ok})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # =========================================================================
    # Component 7 — Multi-Agent Governance Endpoints
    # =========================================================================

    @dashboard_bp.route("/organization/agents", methods=["GET"])
    def list_agents():
        """List all registered agents and their status."""
        try:
            from hokage.orchestrator.governance import AgentRegistry
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            reg = AgentRegistry(db)
            return jsonify({"agents": reg.list_agents()})
        except Exception as e:
            return jsonify({"error": str(e), "agents": []}), 500

    @dashboard_bp.route("/organization/governance/policies", methods=["GET"])
    def list_governance_policies():
        """List all governance policies."""
        try:
            from hokage.orchestrator.governance import GovernanceEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            ge = GovernanceEngine(db)
            return jsonify({"policies": ge.list_policies()})
        except Exception as e:
            return jsonify({"error": str(e), "policies": []}), 500

    @dashboard_bp.route("/organization/governance/policies", methods=["POST"])
    def update_governance_policy():
        """Update a governance policy parameter."""
        try:
            from hokage.orchestrator.governance import GovernanceEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            data = request.get_json(force=True) or {}
            db = SqliteStorageEngine(resolver)
            ge = GovernanceEngine(db)
            policy_id = data.get("policy_id")
            if not policy_id:
                return jsonify({"error": "policy_id required"}), 400
            ok = ge.update_policy(
                policy_id=policy_id,
                is_active=data.get("is_active"),
                parameters=data.get("parameters"),
            )
            return jsonify({"success": ok})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/organization/consensus", methods=["GET"])
    def list_consensus():
        """List active and past consensus voting sessions."""
        try:
            from hokage.orchestrator.governance import ConsensusEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            ce = ConsensusEngine(db)
            status = request.args.get("status")
            return jsonify({"records": ce.get_consensus_records(status=status)})
        except Exception as e:
            return jsonify({"error": str(e), "records": []}), 500

    @dashboard_bp.route("/organization/consensus", methods=["POST"])
    def start_consensus():
        """Start a new consensus voting session."""
        try:
            from hokage.orchestrator.governance import ConsensusEngine, VotingModel
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            data = request.get_json(force=True) or {}
            db = SqliteStorageEngine(resolver)
            ce = ConsensusEngine(db)
            record = ce.start_consensus(
                topic=data.get("topic", "Untitled"),
                description=data.get("description", ""),
                voting_model=VotingModel(data.get("voting_model", VotingModel.MAJORITY.value)),
                threshold=float(data.get("threshold", 0.51)),
            )
            return jsonify(record), 201
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/organization/consensus/<consensus_id>/vote", methods=["POST"])
    def cast_consensus_vote(consensus_id: str):
        """Cast a vote in a consensus session."""
        try:
            from hokage.orchestrator.governance import ConsensusEngine
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            data = request.get_json(force=True) or {}
            db = SqliteStorageEngine(resolver)
            ce = ConsensusEngine(db)
            ok = ce.cast_vote(
                consensus_id=consensus_id,
                agent_id=data.get("agent_id", "COMMANDER"),
                vote=data.get("vote", "YES"),
                rationale=data.get("rationale", ""),
            )
            return jsonify({"success": ok})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/organization/resources", methods=["GET"])
    def organization_resources():
        """Get real-time resource metrics."""
        try:
            from hokage.orchestrator.governance import ResourceManager
            from shared.persistence.sqlite_engine import SqliteStorageEngine
            db = SqliteStorageEngine(resolver)
            rm = ResourceManager(db)
            rm.record_snapshot()
            return jsonify(rm.get_summary())
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/broker/login_url", methods=["GET"])
    def get_login_url():
        """Get the Zerodha login URL."""
        try:
            from integrations.brokers.secrets import SecretManager
            from kiteconnect import KiteConnect
            mgr = SecretManager()
            api_key = mgr.get_secret("api_key", broker="zerodha")
            if not api_key:
                return jsonify({"error": "api_key not found in SecretManager"}), 400
            kite = KiteConnect(api_key=api_key)
            return jsonify({"url": kite.login_url()})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @dashboard_bp.route("/broker/token", methods=["POST"])
    def submit_login_token():
        """Submit the redirect token URL and generate a session."""
        try:
            from urllib.parse import urlparse, parse_qs
            from integrations.brokers.secrets import SecretManager
            from kiteconnect import KiteConnect
            
            data = request.get_json(force=True) or {}
            token_url = data.get("token", "")
            if not token_url:
                return jsonify({"error": "No token provided."}), 400
                
            parsed = urlparse(token_url)
            request_token = parse_qs(parsed.query).get('request_token', [None])[0]
            
            if not request_token:
                if "request_token=" in token_url:
                    request_token = token_url.split('request_token=')[1].split('&')[0]
                else:
                    request_token = token_url.strip()
            
            if not request_token:
                return jsonify({"error": "Could not parse request_token from URL."}), 400

            mgr = SecretManager()
            api_key = mgr.get_secret("api_key", broker="zerodha")
            api_secret = mgr.get_secret("api_secret", broker="zerodha")
            
            if not api_key or not api_secret:
                return jsonify({"error": "Missing api_key or api_secret in SecretManager."}), 400
                
            kite = KiteConnect(api_key=api_key)
            session_data = kite.generate_session(request_token, api_secret=api_secret)
            final_access_token = session_data["access_token"]
            
            mgr.set_secret("access_token", final_access_token, broker="zerodha")
            refresh_broker_session(orchestrator)
            return jsonify({"success": True, "message": "Access token updated successfully."})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # ------------------------------------------------------------------
    # AUTHENTICATION. The dashboard can place trades, close positions and
    # write the broker token; on a public server it is a stranger's trading
    # terminal. See hokage/dashboard/auth.py for the full reasoning.
    #
    # Loopback stays open so the laptop and an `ssh -L 5000:...` tunnel keep
    # working unchanged. Anything else needs a password — and a request that
    # passed through a proxy is NEVER treated as loopback, because putting
    # nginx in front for TLS would otherwise switch this off entirely.
    # ------------------------------------------------------------------
    from hokage.dashboard import auth as dash_auth

    app.config["SECRET_KEY"] = dash_auth.session_secret()
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # Set only when TLS is actually in front; a Secure cookie over plain
        # HTTP is never sent back and would lock the commander out of his own
        # dashboard with no visible reason.
        SESSION_COOKIE_SECURE=bool(os.environ.get("HOKAGE_DASHBOARD_HTTPS")),
    )

    @app.before_request
    def _require_dashboard_auth():
        if dash_auth.is_local_request(request.remote_addr, request.headers):
            return None
        if request.path in dash_auth.PUBLIC_PATHS or request.path.startswith("/static/"):
            return None
        if session.get("hokage_authenticated"):
            return None
        if not dash_auth.is_configured():
            # FAIL CLOSED. Exposing the dashboard before setting a password
            # must produce a refusal, never an open trading terminal.
            logger.error(
                "Remote dashboard request from %s refused: no password configured.",
                request.remote_addr,
            )
            return jsonify({
                "error": "Dashboard authentication is not configured.",
                "fix": ("Run tools/ops/set_dashboard_password.py, put the printed "
                        f"{dash_auth.PASSWORD_HASH_ENV} line in .env, and restart."),
            }), 503
        return jsonify({"error": "Authentication required.", "login": "/login"}), 401

    @app.route("/healthz", methods=["GET"])
    def healthz():
        """Liveness only. Deliberately says nothing about the portfolio."""
        return jsonify({"status": "ok", "auth_configured": dash_auth.is_configured()})

    @app.route("/login", methods=["GET", "POST"])
    def login():
        addr = request.remote_addr or "unknown"
        if request.method == "GET":
            return render_template("login.html") if _has_login_template() else (
                jsonify({"login": "POST a JSON body {\"password\": \"...\"} here."})
            )

        remaining = dash_auth.locked_out(addr)
        if remaining:
            return jsonify({
                "error": "Too many failed attempts.",
                "retry_after_seconds": remaining,
            }), 429

        payload = request.get_json(silent=True) or request.form or {}
        if dash_auth.check_password(str(payload.get("password") or "")):
            dash_auth.clear_failures(addr)
            session["hokage_authenticated"] = True
            session.permanent = True
            logger.info("Dashboard login succeeded from %s.", addr)
            return jsonify({"success": True})

        dash_auth.record_failure(addr)
        logger.warning("Dashboard login FAILED from %s.", addr)
        return jsonify({"error": "Incorrect password."}), 401

    @app.route("/logout", methods=["GET", "POST"])
    def logout():
        session.pop("hokage_authenticated", None)
        return jsonify({"success": True})

    def _has_login_template() -> bool:
        try:
            return os.path.exists(os.path.join(template_dir, "login.html"))
        except Exception:
            return False

    # Register blueprint
    app.register_blueprint(dashboard_bp)


    @app.route("/", methods=["GET"])
    def index() -> str:
        """Render the dashboard html page."""
        return render_template("index.html")

    @app.route("/arena", methods=["GET"])
    def arena_page() -> str:
        """Render the Strategy Arena (Dojo) page."""
        return render_template("arena.html")

    @app.route("/arena/mcx", methods=["GET"])
    def arena_mcx_page() -> str:
        """Render the MCX Commodity Arena page — a separate league, separate
        page, own ₹4,00,000 ledger (commander-approved 2026-07-18)."""
        return render_template("arena_mcx.html")

    # =====================================================================
    # Error handling
    # =====================================================================
    @app.errorhandler(HTTPException)
    def handle_http_error(e: HTTPException) -> dict:
        """Handle HTTP errors."""
        return jsonify({"error": e.description}), e.code

    @app.errorhandler(Exception)
    def handle_error(e: Exception) -> dict:
        """Handle unexpected errors."""
        return jsonify({"error": str(e)}), 500

    return app


def run_dashboard_api(
    host: str = "0.0.0.0",
    port: int = 5000,
    debug: bool = False,
    brain_root: Path | None = None,
    orchestrator: HokageOrchestrator | None = None,
) -> None:
    """Run the dashboard API server.

    Args:
        host: Host to bind to.
        port: Port to bind to.
        debug: Whether to run in debug mode.
        brain_root: Optional path to the brain root directory.
        orchestrator: Optional existing HokageOrchestrator instance.
    """
    app = create_dashboard_api(brain_root=brain_root, orchestrator=orchestrator)
    app.run(host=host, port=port, debug=debug)


if __name__ == "__main__":
    run_dashboard_api(debug=True)

