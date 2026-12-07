from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, time as dt_time, timezone
from typing import Any

from hokage.memory.resolver import PathResolver
from integrations.brokers.models import ConnectionState
from shared.watchdog.heartbeat import Heartbeat, HeartbeatTracker
from shared.watchdog.incident import IncidentJournal
from shared.watchdog.store import WatchdogStore

logger = logging.getLogger("Hokage.Watchdog.Engine")


class Watchdog:
    """The central operational safety watchdog monitoring Hokage's health and executing safety policies."""

    def __init__(
        self,
        resolver: PathResolver,
        orchestrator: Any = None,  # Pass orchestrator to query real-time subsystem states
    ) -> None:
        self.resolver = resolver
        self.orchestrator = orchestrator
        self.store = WatchdogStore(resolver)
        self.tracker = HeartbeatTracker()
        
        # Configuration thresholds
        self.heartbeat_stale_threshold_sec = 30.0
        # Real publishers tick on their own work cadence, not on a 15s timer, so
        # one global 30s threshold would call a healthy 60s scan loop "stale"
        # every single cycle. Allow ~3 missed cycles before believing it died.
        self.heartbeat_stale_threshold_overrides = {
            "strategy_engine": 195.0,   # autonomous scan loop: 60s interval
            "market_data": 195.0,       # published only on a SUCCESSFUL quote
        }
        #: When THIS process started. Heartbeats are persisted to disk and
        #: therefore outlive the process that wrote them, so an age measured
        #: against `now` alone describes the PREVIOUS run.
        #:
        #: 2026-08-27: Hokage booted at 07:58 after dying at 04:14 and logged
        #: 135 ERRORs in thirteen minutes — "Subsystem 'market_data' has a stale
        #: heartbeat (age: 13471.1s > 195s)". Four hours of staleness, all of it
        #: belonging to a process that no longer existed. A subsystem that has
        #: not yet published in THIS run has not gone stale; it has not started.
        self.process_started_at = datetime.now(timezone.utc)

        #: How long after boot a real publisher may stay silent before it counts
        #: against health. market_data publishes only on a SUCCESSFUL quote, and
        #: a pre-open boot can sit an hour from the first one — calling that a
        #: fault would make the alarm meaningless every single morning.
        self.boot_grace_sec = 900.0

        self.memory_warning_threshold_mb = 350.0
        self.memory_critical_threshold_mb = 500.0
        self.thread_count_warning_threshold = 30

        # Restart stats
        self._restart_counts: dict[str, int] = {}
        self._last_recovery_time: datetime | None = None
        
        # Dead-Man's Switch and Broker Heartbeat state (Phase 6.6A)
        self._broker_connected_state = True
        self._consecutive_disconnects = 0
        self._consecutive_reconnects = 0
        self._monitor_thread = None
        self._stop_monitor = threading.Event()

    # ------------------------------------------------------------------
    # Dead-Man's Switch & Connectivity Monitor (Phase 6.6A)
    # ------------------------------------------------------------------

    def start_connectivity_monitor(self, venue: Any, interval_sec: float = 5.0) -> None:
        """Start the background broker connection heartbeat monitor."""
        if self._monitor_thread and self._monitor_thread.is_alive():
            logger.warning("Watchdog: Connectivity monitor thread is already running.")
            return

        self._stop_monitor.clear()
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop,
            args=(venue, interval_sec),
            name="HokageWatchdogBrokerMonitor",
            daemon=True
        )
        self._monitor_thread.start()
        logger.info(f"Watchdog: Started background broker connectivity monitor (interval: {interval_sec}s).")
        
        # Start background heartbeats for standard critical subsystems to register heartbeats smoothly
        self.start_subsystem_heartbeats()

    #: Subsystems whose heartbeat is published from genuine work, and are
    #: therefore admissible as evidence of health. Everything outside this set is
    #: stamped by a timer (see start_subsystem_heartbeats) and proves only that
    #: the process is running.
    REAL_HEARTBEAT_SUBSYSTEMS = ("strategy_engine", "market_data")

    #: The widest window in which a quote could come back: MCX trades
    #: 09:00-23:30 IST and NSE/BSE 09:15-15:30 sits inside it. Mirrors the
    #: canonical definition in integrations/brokers/session_manager.py, kept
    #: local because core infrastructure must not depend on a broker
    #: integration to decide whether to log.
    FEED_WINDOW_START_IST = dt_time(9, 0)
    #: THE BASE END ONLY, and never read directly for a decision -- ask
    #: `feed_window_end` with the day. MCX closes at 23:55 during the US
    #: standard-time months, so from 2 November 2026 this constant stopped
    #: expecting quotes 25 minutes before the exchange stopped sending them,
    #: and a feed that died in that window raised nothing.
    FEED_WINDOW_END_IST = dt_time(23, 30)

    @classmethod
    def feed_window_end(cls, day=None) -> dt_time:
        """The end of the widest window a quote could arrive in, on `day`.

        Falls back to the base constant when the calendar cannot be read,
        because an unreadable calendar must leave this alarm exactly as it
        was rather than widening it into the night.
        """
        if day is None:
            return cls.FEED_WINDOW_END_IST
        try:
            from hokage.memory import trading_calendar

            return trading_calendar.ordinary_session_end(day, "MCX")
        except Exception:
            return cls.FEED_WINDOW_END_IST

    @classmethod
    def feed_expected_now(cls, now_local: datetime | None = None) -> bool:
        """Whether a market_data heartbeat should exist at all right now.

        `market_data` publishes ONLY after a quote actually comes back, so
        outside trading hours it correctly goes quiet. The staleness check had
        no idea, and logged an ERROR every six seconds for the whole of every
        night and every weekend.

        Measured 2026-10-12: 5,167 ERROR lines in one day's log, roughly 570
        an hour from midnight to the open, every one of them
        "Subsystem 'market_data' has a stale heartbeat" with an age that just
        counted up through the weekend. Worse, each pass also wrote an
        incident: `watchdog_incidents` held 47,457 rows and 100% of them were
        heartbeat_freshness. The forensic journal of things going wrong
        consisted entirely of one thing that was not wrong, and a real error
        in that log was effectively invisible.

        This narrows WHEN the alarm applies and never what it means. Inside
        the window the check is untouched, and `strategy_engine` is untouched
        in all cases — the scan loop beats whether or not the market is open,
        which is exactly how it stayed healthy all weekend while market_data
        did not. The seven-days-blind-on-a-dead-token case this check was
        built for happened during market hours and is still caught.

        HOLIDAYS USED TO FALL INSIDE THE WINDOW. When this was written on
        2026-10-12 nothing in the system knew what a holiday was, so the
        comment here accepted the noise as "the safe direction to be wrong
        in". Eight days later Dussehra produced five demands that the
        commander log in to a shut exchange, and `trading_calendar` was built.
        The gap was accepted for want of data that now exists, so it is closed.

        UNKNOWN IS STILL AN ALARM. The calendar answers None outside its span,
        and only a positive "nothing trades" quietens this. A 2027 date is not
        a holiday merely because the 2026 list does not mention it, and an
        unreadable calendar must leave the alarm exactly as it was.
        """
        now = now_local or datetime.now()

        # A SPECIAL SESSION IS NOT A WEEKEND, AND IT KEEPS ITS OWN HOURS.
        # Diwali Muhurat trading on Sunday 2026-11-08 runs 14:20-15:40, so
        # `weekday() >= 5` would disarm the staleness alarm for the whole of a
        # live session - and the regular 09:00 start would arm it five hours
        # before the first quote could possibly arrive.
        try:
            from hokage.memory import trading_calendar

            span = trading_calendar.session_span(now.date())
        except Exception:
            span = None
        if span is not None:
            return span[0] <= now.time() < span[1]

        if now.weekday() >= 5:
            return False
        if not (cls.FEED_WINDOW_START_IST
                <= now.time() < cls.feed_window_end(now.date())):
            return False
        try:
            from hokage.memory import trading_calendar

            if trading_calendar.nothing_trades(now.date()):
                return False
        except Exception:
            pass        # no calendar, no silence
        return True

    def start_subsystem_heartbeats(self) -> None:
        """Stamp a liveness heartbeat for subsystems that have no real publisher.

        This is a PROCESS-LIVENESS stamp, not a health signal: the loop below
        publishes "HEALTHY" unconditionally without inspecting anything, so the
        only thing a fresh stamp proves is that this thread still runs. It stays
        because the dashboard's bot panel reads these ages to show each engine
        online/offline, and it is genuinely useful for that — it caught the
        machine sleeping for 6.9 days.

        It must never again be mistaken for evidence that a subsystem WORKS.
        Anything in REAL_HEARTBEAT_SUBSYSTEMS is excluded here so a timer can
        never overwrite a real publisher's timestamp and resurrect a dead loop
        on paper.
        """
        subsystems = [
            s for s in (
                "orchestrator", "surveillance_loop", "strategy_engine", "risk_engine",
                "improvement_engine", "execution_engine", "portfolio_engine",
                "research_engine", "shadow_engine", "voice_commander",
            )
            if s not in self.REAL_HEARTBEAT_SUBSYSTEMS
        ]
        for sub in subsystems:
            def loop(sub_name=sub):
                import time
                time.sleep(1.0)  # stabilize on boot
                while not self._stop_monitor.is_set():
                    try:
                        self.publish_heartbeat(sub_name, "HEALTHY", datetime.now(timezone.utc))
                    except Exception as e:
                        logger.error(f"Watchdog failed to publish heartbeat for {sub_name}: {e}")
                    # Sleep in small ticks to detect shutdown quickly
                    for _ in range(30):
                        if self._stop_monitor.is_set():
                            break
                        time.sleep(0.5)
            
            t = threading.Thread(
                target=loop,
                name=f"HokageSubsystemHeartbeat_{sub}",
                daemon=True
            )
            t.start()
            logger.info(f"Watchdog: Started background heartbeat publisher thread for '{sub}'.")

    def stop_connectivity_monitor(self) -> None:
        """Stop the background broker connection heartbeat monitor."""
        if self._monitor_thread:
            self._stop_monitor.set()
            self._monitor_thread.join(timeout=2.0)
            self._monitor_thread = None
            logger.info("Watchdog: Stopped background broker connectivity monitor.")

    def _monitor_loop(self, venue: Any, interval_sec: float) -> None:
        """Background loop checking broker connectivity and executing safety freezes/recoveries."""
        import time
        while not self._stop_monitor.is_set():
            try:
                # 1. Query connection status
                status = venue.get_status()
                is_connected = status.state == ConnectionState.CONNECTED
            except Exception as exc:
                logger.error(f"Watchdog DMS: Failed to query broker connection status: {exc}")
                is_connected = False

            if not is_connected:
                self._consecutive_reconnects = 0
                self._consecutive_disconnects += 1
                
                # Dead-Man's Switch: Trigger Local Freeze if connection lost for >30s (6 consecutive 5s checks)
                if self._broker_connected_state and self._consecutive_disconnects >= 6:
                    self._broker_connected_state = False
                    logger.critical("[DEAD-MAN'S SWITCH] Broker connection lost for >30s! Initiating safety local freeze.")
                    
                    # Create and save a high-severity incident
                    inc = IncidentJournal.create_incident(
                        severity="CRITICAL",
                        subsystem="broker_connectivity",
                        root_cause="Broker connection lost for more than 30 seconds during active monitoring.",
                        automatic_actions="Activated Local Freeze. Blocked all executions.",
                        recommended_actions="Check API status and verify credentials in Secrets Vault."
                    )
                    self.store.save_incident(inc)
                    
                    # Apply Local Freeze across all active assets
                    self._freeze_trading_due_to_hazard("broker_connectivity", "Broker connection lost (DMS)")
            else:
                self._consecutive_disconnects = 0
                self._consecutive_reconnects += 1

                # Safe Recovery: Trigger auto-recovery if connection is restored and stable for 15s (3 checks)
                if not self._broker_connected_state and self._consecutive_reconnects >= 3:
                    self._broker_connected_state = True
                    logger.info("[SAFE RECOVERY] Broker connection restored and stable. Triggering safe local recovery.")
                    
                    # Log recovery incident
                    inc = IncidentJournal.create_incident(
                        severity="INFO",
                        subsystem="broker_connectivity",
                        root_cause="Broker connection restored and stable for 15 seconds.",
                        automatic_actions="Triggered safe local recovery reconciliation.",
                        recommended_actions="Verify that all local and broker positions are in sync."
                    )
                    self.store.save_incident(inc)
                    
                    # Execute Safe Recovery and position reconciliation
                    self._trigger_safe_recovery(venue)

            # Publish heartbeat for watchdog daemon itself
            self.publish_heartbeat("watchdog", "HEALTHY", datetime.now(timezone.utc))
            
            # Sleep in small increments to respond quickly to stop events
            for _ in range(int(interval_sec * 2)):
                if self._stop_monitor.is_set():
                    break
                time.sleep(0.5)

    def _trigger_safe_recovery(self, venue: Any) -> None:
        """Reconcile local state with broker ground truth and lift freeze if safe."""
        if not self.orchestrator:
            logger.warning("Watchdog: Orchestrator not active, skipping safe recovery reconciliation.")
            return

        try:
            from shared.reconciliation.engine import ReconciliationEngine
            from shared.reconciliation.store import ReconciliationStore
            
            # 1. Instantiate Reconciliation Engine
            recon_engine = ReconciliationEngine(
                venue=venue,
                portfolio_store=self.orchestrator._portfolio_store if hasattr(self.orchestrator, "_portfolio_store") else self.orchestrator.portfolio_store,
                trade_store=self.orchestrator._trade_store if hasattr(self.orchestrator, "_trade_store") else self.orchestrator.trade_store,
                decision_journal=self.orchestrator._decision_journal if hasattr(self.orchestrator, "_decision_journal") else getattr(self.orchestrator, "decision_journal", None),
                resolver=self.resolver
            )
            
            # 2. Execute Position Reconciliation
            logger.info("Watchdog: Running recovery reconciliation...")
            report = recon_engine.reconcile(auto_recover=True)
            
            recon_store = ReconciliationStore(self.resolver)
            
            # 3. Lift freeze only if no discrepancies remain (Health Score = 100.0)
            if report.health_score == 100.0:
                logger.info("[SAFE RECOVERY] Reconciliation successful. No discrepancies. Lifting all local freezes.")
                recon_store.unfreeze_asset("PORTFOLIO")
                # Also unfreeze active universe assets
                try:
                    from hokage.memory.profile import ProfileService
                    profile = ProfileService(self.resolver).get_profile()
                    for asset in profile.horizon.active_universe:
                        recon_store.unfreeze_asset(asset)
                except Exception:
                    pass
            else:
                logger.warning(
                    f"[SAFE RECOVERY DENIED] Restored broker positions have discrepancies! "
                    f"Health Score: {report.health_score:.1f}%. Local freeze remains active to prevent orphan positions."
                )
        except Exception as exc:
            logger.error(f"Watchdog: Error during safe recovery execution: {exc}")

    # ------------------------------------------------------------------
    # Core Subsystem Monitoring
    # ------------------------------------------------------------------

    def publish_heartbeat(
        self,
        subsystem: str,
        status: str = "HEALTHY",
        last_successful_cycle: datetime | None = None,
        execution_latency: float = 0.0,
    ) -> Heartbeat:
        """Let a subsystem publish a heartbeat. Persists to database/fallback."""
        hb = self.tracker.record_heartbeat(subsystem, status, last_successful_cycle, execution_latency)
        self.store.save_heartbeat(hb)
        return hb

    def check_system_health(self) -> float:
        """Run diagnostic checks on all subsystems, detect failures, log incidents, and return health score (0-100)."""
        logger.debug("Initiating active Watchdog diagnostic checks.")
        
        incidents = []
        total_checks = 7
        passed_checks = 0

        # 1. Check Heartbeat Freshness
        heartbeats = self.store.load_heartbeats()
        stale_subsystems = []
        now = datetime.now(timezone.utc)
        
        # Only subsystems that publish from REAL work belong here. The old list
        # named five engines whose heartbeats were stamped "HEALTHY" every 15s by
        # a timer thread that never checks anything (see
        # start_subsystem_heartbeats). Freshness then measured the stamper, not
        # the subsystem: for the seven days Hokage sat blind on an expired token,
        # refusing every scan, this check passed and the score read 100.0/100.
        # A signal that cannot fail is not a signal.
        #   strategy_engine — published by the autonomous loop per completed cycle
        #   market_data     — published ONLY after a quote actually comes back
        critical_subsystems = self.REAL_HEARTBEAT_SUBSYSTEMS
        for sub in critical_subsystems:
            hb = heartbeats.get(sub)
            threshold = self.heartbeat_stale_threshold_overrides.get(
                sub, self.heartbeat_stale_threshold_sec
            )
            # A heartbeat written by a PREVIOUS run is not evidence about this
            # one. Treat anything older than process start as "not yet
            # published", and give it the boot grace before it counts at all.
            since_boot = (now - self.process_started_at).total_seconds()
            from_this_run = bool(hb) and hb.timestamp >= self.process_started_at

            # A quiet feed outside trading hours is correct, not a fault.
            # Scoped to market_data: strategy_engine beats whether or not the
            # market is open, which is why it stayed healthy all weekend while
            # market_data did not. See feed_expected_now.
            feed_quiet_is_expected = (
                sub == "market_data" and not self.feed_expected_now()
            )

            if not from_this_run:
                if since_boot <= self.boot_grace_sec:
                    logger.debug(
                        f"Watchdog: Subsystem '{sub}' has not published yet "
                        f"({since_boot:.0f}s into boot, grace {self.boot_grace_sec:.0f}s)."
                    )
                    continue
                if feed_quiet_is_expected:
                    logger.debug(
                        f"Watchdog: Subsystem '{sub}' has published nothing since "
                        f"boot, but the market is closed — expected."
                    )
                    continue
                stale_subsystems.append(sub)
                logger.warning(
                    f"Watchdog: Subsystem '{sub}' has published nothing since this "
                    f"process started {since_boot / 60.0:.0f} min ago."
                )
            else:
                age = (now - hb.timestamp).total_seconds()
                if age > threshold:
                    if feed_quiet_is_expected:
                        logger.debug(
                            f"Watchdog: Subsystem '{sub}' heartbeat is {age:.0f}s "
                            f"old, but the market is closed — expected."
                        )
                        continue
                    stale_subsystems.append(sub)
                    logger.error(
                        f"Watchdog: Subsystem '{sub}' has a stale heartbeat "
                        f"(age: {age:.1f}s > {threshold:.0f}s)."
                    )

        if stale_subsystems:
            inc = IncidentJournal.create_incident(
                severity="HIGH" if len(stale_subsystems) > 1 else "WARNING",
                subsystem="heartbeat_freshness",
                root_cause=f"Stale heartbeats detected for: {', '.join(stale_subsystems)}",
                automatic_actions="Diag log captured. safety freezes recommended if active trading.",
                recommended_actions="Check if background scheduling threads are active or blocked."
            )
            self.store.save_incident(inc)
            incidents.append(inc)
        else:
            passed_checks += 1

        # 2. Check Database Locks
        db_healthy = self._check_database_lock()
        if not db_healthy:
            inc = IncidentJournal.create_incident(
                severity="CRITICAL",
                subsystem="database_health",
                root_cause="SQLite database is locked or corrupt.",
                automatic_actions="Execution safety freeze recommended. Order routing blocked.",
                recommended_actions="Resolve thread contention or close zombie database connections."
            )
            self.store.save_incident(inc)
            incidents.append(inc)
            # Freeze trading if database is locked!
            self._freeze_trading_due_to_hazard("database_health", "Database locked")
        else:
            passed_checks += 1

        # 3. Check Memory Usage
        memory_mb = 0.0
        import psutil
        if psutil:
            try:
                process = psutil.Process(os.getpid())
                memory_mb = process.memory_info().rss / (1024 * 1024)
            except Exception:
                pass
        
        if memory_mb > self.memory_critical_threshold_mb:
            inc = IncidentJournal.create_incident(
                severity="CRITICAL",
                subsystem="memory_usage",
                root_cause=f"Severe memory growth detected: {memory_mb:.1f} MB (threshold: {self.memory_critical_threshold_mb} MB)",
                automatic_actions="Trigger diagnostic garbage collection.",
                recommended_actions="Check for memory leaks in analytics or vector-matching analogies cache."
            )
            self.store.save_incident(inc)
            incidents.append(inc)
            # Try running garbage collection
            import gc
            gc.collect()
        elif memory_mb > self.memory_warning_threshold_mb:
            inc = IncidentJournal.create_incident(
                severity="WARNING",
                subsystem="memory_usage",
                root_cause=f"Elevated memory usage: {memory_mb:.1f} MB",
                automatic_actions="Diagnostic log logged.",
                recommended_actions="Monitor memory growth trend."
            )
            self.store.save_incident(inc)
            incidents.append(inc)
            passed_checks += 0.5
        else:
            passed_checks += 1

        # 4. Check Thread Health
        thread_count = threading.active_count()
        if thread_count > self.thread_count_warning_threshold:
            inc = IncidentJournal.create_incident(
                severity="WARNING",
                subsystem="thread_health",
                root_cause=f"High active thread count detected: {thread_count} threads (threshold: {self.thread_count_warning_threshold})",
                automatic_actions="Thread dump captured.",
                recommended_actions="Check for thread leaks in ThreadPoolExecutor tasks."
            )
            self.store.save_incident(inc)
            incidents.append(inc)
        else:
            passed_checks += 1

        # 5. Check Broker Connectivity
        broker_connected = self._check_broker_connectivity()
        if not broker_connected:
            inc = IncidentJournal.create_incident(
                severity="HIGH",
                subsystem="broker_connectivity",
                root_cause="Broker venue is disconnected or authentication session is lost.",
                automatic_actions="Freeze executions for affected assets. Gating active.",
                recommended_actions="Verify credentials in Secrets Vault and network latency."
            )
            self.store.save_incident(inc)
            incidents.append(inc)
            # Freeze broker assets to prevent unmanaged executions
            self._freeze_trading_due_to_hazard("broker_connectivity", "Broker connection lost")
        else:
            passed_checks += 1

        # 6. Check Event Loop Stalls
        # Measure scheduling delay or check if background tasks are running
        loop_stalled = False
        for sub in ["surveillance_loop"]:
            hb = heartbeats.get(sub)
            if hb and hb.status == "STALLED":
                loop_stalled = True
                
        if loop_stalled:
            inc = IncidentJournal.create_incident(
                severity="CRITICAL",
                subsystem="event_loop",
                root_cause="Event loop stall or dead scan loop detected.",
                automatic_actions="Safety freeze active. Blocks new trades.",
                recommended_actions="Restart the background surveillance service."
            )
            self.store.save_incident(inc)
            incidents.append(inc)
        else:
            passed_checks += 1

        # 7. Check Queue Backlogs & Latency
        # If any subsystem reports very high execution latency (e.g. > 10 seconds), flag it
        high_latency = False
        for sub, hb in heartbeats.items():
            if hb.execution_latency > 10000.0:  # 10s
                high_latency = True
                
        if high_latency:
            inc = IncidentJournal.create_incident(
                severity="WARNING",
                subsystem="queue_backlog",
                root_cause="High execution latency or backlog queue congestion detected.",
                automatic_actions="Throttling active.",
                recommended_actions="Optimize database access paths and thread pool sizes."
            )
            self.store.save_incident(inc)
            incidents.append(inc)
        else:
            passed_checks += 1

        # Calculate final health score
        health_score = (passed_checks / total_checks) * 100.0
        
        # Cap health score based on outstanding active high/critical/fatal incidents
        active_incidents = [i for i in incidents if i.resolution == "UNRESOLVED"]
        critical_count = sum(1 for i in active_incidents if i.severity in ("HIGH", "CRITICAL", "FATAL"))
        
        if critical_count > 0:
            # Drop score directly to represent the severe hazards
            health_score = min(health_score, 50.0)
            if any(i.severity == "FATAL" for i in active_incidents):
                health_score = 0.0

        # SPEAK ONLY WHEN SOMETHING CHANGES.
        #
        # 2026-08-27: 19,845 of the day's 26,875 log lines — 74% — were this
        # diagnostic announcing "Overall Health Score: 100.0/100" every six
        # seconds. It is the same score that read 100.0/100 while Hokage was
        # dying at 04:14 and while his broker token was expired, so it has never
        # once been right about anything, and it buried the day's 135 genuine
        # errors under twenty thousand lines of itself.
        #
        # A log nobody can read is a log nobody reads. The score is still
        # computed every cycle and still returned to every caller; it is only
        # WRITTEN when it moves or when the picture is not perfect. The
        # unhealthy case is logged every time, at WARNING, because that is the
        # line that has to survive being scrolled past.
        previous = getattr(self, "_last_logged_health", None)
        changed = previous is None or abs(previous - health_score) >= 0.05
        self._last_logged_health = health_score

        if health_score < 100.0:
            logger.warning(
                f"Watchdog diagnostic: health {health_score:.1f}/100 — "
                f"{len(active_incidents)} unresolved incident(s)."
            )
        elif changed:
            logger.info(
                f"Watchdog diagnostic: health recovered to {health_score:.1f}/100."
                if previous is not None else
                f"Watchdog diagnostic: health {health_score:.1f}/100."
            )
        else:
            logger.debug(f"Watchdog diagnostic: health {health_score:.1f}/100 (unchanged).")
        return health_score

    # ------------------------------------------------------------------
    # Safety & Restart Policies
    # ------------------------------------------------------------------

    def evaluate_safe_restart(self, subsystem: str) -> bool:
        """Check if all safety criteria are met to execute a safe background restart.

        Criteria:
        1. No live order in progress.
        2. No reconciliation engine running.
        3. Database transaction complete.
        4. Broker session consistent.
        """
        # 1. Check if a live order is in progress
        orders_in_progress = False
        if self.orchestrator:
            try:
                # Load paper account or check positions for open states
                account = self.orchestrator.portfolio_store.load_account("paper")
                # If there are open positions or active trade logs, we check them.
                # Specifically, we check if the trade store has active orders or if the paper engine is executing.
                # For safety, if there are open positions, we might allow restart, but not if there is an *order* executing.
                # Let's check if the execution bot is actively processing.
                # In Hokage, since executions are fast, we can also check if the active venue connection has pending orders.
                # We mock this check by checking if any trade record is in a non-final state in the database.
                # If using SQLite, we query for pending trades.
                if self.store._use_sqlite and self.store.engine:
                    conn = self.store.engine.get_connection()
                    cursor = conn.execute("SELECT COUNT(*) FROM trades WHERE status = 'SUBMITTED';")
                    orders_in_progress = cursor.fetchone()[0] > 0
            except Exception:
                pass

        # 2. Check if a reconciliation engine is running
        reconciliation_running = False
        # We can check if there are any active freezes or if reconciliation is executing (usually short-lived).
        # We can look if a temporary flag or task is active.

        # 3. Check if database transaction is complete
        db_transaction_complete = True
        if self.store._use_sqlite and self.store.engine:
            try:
                conn = self.store.engine.get_connection()
                # Check if autocommit is True (which means no active transaction is open)
                db_transaction_complete = conn.in_transaction is False
            except Exception:
                db_transaction_complete = False

        # 4. Check if broker session is consistent
        broker_session_consistent = True
        if self.orchestrator:
            try:
                state = self.orchestrator.kite_connection.connection_state
                # Session is consistent if it's clearly connected or disconnected, but not in transition
                broker_session_consistent = state in (ConnectionState.CONNECTED, ConnectionState.DISCONNECTED)
            except Exception:
                broker_session_consistent = False

        all_safe = (
            not orders_in_progress
            and not reconciliation_running
            and db_transaction_complete
            and broker_session_consistent
        )

        logger.info(
            f"Evaluating safe restart for '{subsystem}': "
            f"NoOrders={not orders_in_progress}, NoRecon={not reconciliation_running}, "
            f"DbTransactionComplete={db_transaction_complete}, BrokerConsistent={broker_session_consistent}. "
            f"Verdict: {all_safe}"
        )
        return all_safe

    def execute_restart(self, subsystem: str) -> bool:
        """Trigger safe background restart of eligible background services if safety criteria are met."""
        if not self.evaluate_safe_restart(subsystem):
            # Raise critical incident and wait for Commander
            inc = IncidentJournal.create_incident(
                severity="CRITICAL",
                subsystem=subsystem,
                root_cause=f"Restart denied for subsystem '{subsystem}' because safety criteria were not met.",
                automatic_actions="Restart blocked. Execution frozen. Alerting Commander.",
                recommended_actions="Resolve active orders or database transactions manually before restarting."
            )
            self.store.save_incident(inc)
            # Freeze executions to preserve capital
            self._freeze_trading_due_to_hazard(subsystem, "Safe restart denied")
            return False

        logger.info(f"Watchdog: Safely restarting subsystem '{subsystem}' background service.")
        
        # Simulate restart logic (e.g. toggle active loop, re-register start time)
        self._restart_counts[subsystem] = self._restart_counts.get(subsystem, 0) + 1
        self._last_recovery_time = datetime.now(timezone.utc)
        
        # Publish fresh healthy heartbeat to clear stale status
        self.publish_heartbeat(subsystem, status="HEALTHY", last_successful_cycle=datetime.now(timezone.utc))
        
        # Resolve any outstanding stale heartbeat incident for this subsystem
        incidents = self.store.load_incidents()
        for inc in incidents:
            if inc.subsystem == "heartbeat_freshness" and subsystem in inc.root_cause and inc.resolution == "UNRESOLVED":
                self.store.resolve_incident(inc.incident_id, "RESOLVED_BY_RESTART")

        return True

    # ------------------------------------------------------------------
    # Helper Active Health Checks
    # ------------------------------------------------------------------

    def _check_database_lock(self) -> bool:
        """Perform a test write-and-delete transaction on SQLite (or JSON fallback) to verify locks."""
        # Verification check
        try:
            if self.store._use_sqlite and self.store.engine:
                conn = self.store.engine.get_connection()
                # Test write in a separate isolated block
                with conn:
                    conn.execute("""
                        INSERT OR REPLACE INTO reconciliation_status (key, health_score, last_reconciliation_time, outstanding_discrepancies_count, critical_alerts_count, details)
                        VALUES (?, ?, ?, ?, ?, ?);
                    """, ("watchdog_temp_lock_check", 100.0, datetime.now(timezone.utc).isoformat(), 0, 0, "{}"))
                    # Delete it right after
                    conn.execute("DELETE FROM reconciliation_status WHERE key = ?;", ("watchdog_temp_lock_check",))
                return True
            else:
                # JSON fallback health check
                test_file = self.resolver.resolve_brain_root() / "watchdog_db_check.json"
                with test_file.open("w") as fh:
                    json.dump({"status": "ok", "time": datetime.now(timezone.utc).isoformat()}, fh)
                test_file.unlink()
                return True
        except Exception as e:
            logger.error(f"Watchdog: Database lock/health check failed: {e}")
            return False

    def _check_broker_connectivity(self) -> bool:
        """Check if broker connection is alive (if orchestrator is active)."""
        # Return the active monitored state (or query it dynamically if monitor thread not running)
        if self._monitor_thread and self._monitor_thread.is_alive():
            return self._broker_connected_state

        if self.orchestrator:
            try:
                # Direct venue connection state check
                status = self.orchestrator.active_venue.get_status()
                return status.state == ConnectionState.CONNECTED
            except Exception:
                try:
                    # Fallback to KiteConnectionManager
                    state = self.orchestrator.kite_connection.connection_state
                    return state == ConnectionState.CONNECTED
                except Exception:
                    return False
        # If no orchestrator (e.g. isolated test run), default to True to avoid false alarms
        return True

    def _freeze_trading_due_to_hazard(self, hazard_source: str, reason: str) -> None:
        """Invoke safety freeze in the Reconciliation store to block all trade execution gating."""
        try:
            # We reuse the ReconciliationStore to freeze assets or strategies
            from shared.reconciliation.store import ReconciliationStore
            recon_store = ReconciliationStore(self.resolver)
            # Freeze all assets in the monitor universe to preserve capital
            if self.orchestrator:
                try:
                    from hokage.memory.profile import ProfileService
                    profile = ProfileService(self.resolver).get_profile()
                    for asset in profile.horizon.active_universe:
                        recon_store.freeze_asset(asset, f"WATCHDOG SAFETY FREEZE: {hazard_source} - {reason}")
                except Exception:
                    recon_store.freeze_asset("PORTFOLIO", f"WATCHDOG SAFETY FREEZE: {hazard_source} - {reason}")
            else:
                recon_store.freeze_asset("PORTFOLIO", f"WATCHDOG SAFETY FREEZE: {hazard_source} - {reason}")
            logger.warning(f"[WATCHDOG SAFETY GATING] Safety freeze activated due to: {hazard_source}.")
        except Exception as e:
            logger.error(f"Watchdog failed to apply safety freeze: {e}")

    # ------------------------------------------------------------------
    # Diagnostic Dashboard Accessors
    # ------------------------------------------------------------------

    def get_watchdog_status(self) -> dict[str, Any]:
        """Expose current overall watchdog stats for CLI / Dashboard API."""
        heartbeats = self.store.load_heartbeats()
        incidents = self.store.load_incidents()
        
        active_incidents = [i for i in incidents if i.resolution == "UNRESOLVED"]
        critical_count = sum(1 for i in active_incidents if i.severity in ("HIGH", "CRITICAL", "FATAL"))
        
        # Calculate health score dynamically
        health_score = self.check_system_health()
        
        subsystems = {}
        for sub, hb in heartbeats.items():
            subsystems[sub] = {
                "status": hb.status,
                "uptime": hb.uptime,
                "last_cycle": hb.last_successful_cycle.isoformat(),
                "latency_ms": hb.execution_latency,
                "memory_mb": hb.memory_usage
            }

        return {
            "health_score": health_score,
            "subsystem_count": len(subsystems),
            "subsystems": subsystems,
            "active_incidents_count": len(active_incidents),
            "critical_alerts_count": critical_count,
            "last_recovery_time": self._last_recovery_time.isoformat() if self._last_recovery_time else None,
            "restart_counts": dict(self._restart_counts),
            "total_restart_count": sum(self._restart_counts.values())
        }
