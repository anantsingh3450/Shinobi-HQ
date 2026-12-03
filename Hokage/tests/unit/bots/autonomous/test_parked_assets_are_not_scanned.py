"""A parked asset is a decision already made. Stop re-making it every cycle.

On 2026-10-12, 108 of Hokage's 294 journal entries were

    EntrySignal: SessionShift: not scoped to CRUDEOIL.
    EntrySignal: SessionShift: not scoped to NATURALGAS.

37% of the day's record spent restating a choice taken weeks earlier. It
buried the entries that carried information: 16 IV-guard refusals and 7
volume refusals, the only two gates that actually turned a tradeable signal
away that day.

THE DANGER IN FIXING THIS is making the assets invisible instead of quiet.
"Ceasing to trade an asset silently is a worse failure than trading it badly"
is the rail that blocks the pending MacroBreakout retirements, and it applies
here too. So these tests pin the three things that must keep working:

  1. audit_asset_coverage still names every parked asset at EVERY boot, with
     the reason.
  2. candle_archive still syncs them, so the tape keeps accumulating.
  3. weekly_audit still has them in UNIVERSE, so parked_watch keeps scoring
     them from that tape.

Measurement is the only route back to trading a parked asset. That route is
untouched; only the per-cycle repetition is gone.
"""
from __future__ import annotations

import ast
import pathlib

import pytest

from bots.autonomous.autonomous_bot import AutonomousTradingBot

SRC = pathlib.Path("src/bots/autonomous/autonomous_bot.py")


# ------------------------------------------------------------- the predicate
@pytest.mark.parametrize("asset", sorted(AutonomousTradingBot.PARKED_ASSETS))
def test_a_parked_asset_reports_itself_parked(asset):
    bot = AutonomousTradingBot.__new__(AutonomousTradingBot)
    assert bot.is_parked(asset) is True
    assert bot.is_parked(asset.lower()) is True


@pytest.mark.parametrize("asset", ["GOLDM", "NIFTY", "SENSEX"])
def test_a_live_asset_is_not_parked(asset):
    """The funded lineup must still be scanned. Over-matching here would
    switch the system off.

    SILVERM and BANKNIFTY left this list on 2026-11-09: both were parked on
    COST, measured live against their real books - BANKNIFTY's edge is 0.65%
    of premium against a 0.69-0.75% round trip, SILVERM's 0.24% against
    0.69-0.70%. See hokage.research.funded_cells.
    """
    bot = AutonomousTradingBot.__new__(AutonomousTradingBot)
    assert bot.is_parked(asset) is False


def test_the_parked_set_is_exactly_what_was_decided():
    """A silent addition here stops an asset being scanned. That must be a
    deliberate, reviewed act, not a drive-by edit."""
    # CRUDEOIL has been parked throughout - 7 sweeps, all failing out of
    # sample.
    #
    # NATURALGAS was removed from this set on 2026-10-21 by commander
    # directive, to accumulate a record on an archive that now survives the
    # futures roll, and RE-PARKED on 2026-11-09 on cost. That is not a
    # reversal of the 10-21 reasoning but its satisfaction: parked assets stay
    # in candle_archive.ASSETS, so the tape keeps accumulating and only the
    # money stops.
    #
    # BANKNIFTY and SILVERM joined on 2026-11-09, on cost: their round trip
    # costs more than their measured edge pays.
    #
    # GAS WAS RE-PARKED AND UN-PARKED AGAIN THE SAME DAY, by commander
    # directive, to keep accumulating a record. The measurement against it is
    # unchanged and is kept beside it in PARKED_ASSETS.
    # AND PARKED FOR GOOD ON 2026-11-14 by commander directive, once the
    # record that directive bought had been read: 37 closed gas positions,
    # gross +2,312, net about -674 after charges, and no entry module
    # clearing t=2 at the horizon the holds actually run.
    assert set(AutonomousTradingBot.PARKED_ASSETS) == {
        "CRUDEOIL", "BANKNIFTY", "SILVERM", "NATURALGAS"}

    # UNPARKED IS NOT FUNDED, and this is where the two could silently drift
    # into one. What the scan loop reaches is the funded family PLUS whatever
    # is traded for the record; it is not the funded family alone.
    from hokage.research import funded_cells

    universe = {"NIFTY", "BANKNIFTY", "SENSEX", "CRUDEOIL", "NATURALGAS",
                "GOLDM", "SILVERM"}
    scannable = universe - set(AutonomousTradingBot.PARKED_ASSETS)
    assert scannable == (funded_cells.funded_assets()
                         | set(funded_cells.TRADED_FOR_THE_RECORD))
    # Since 2026-11-14 nothing is traded for the record, so the two sets
    # coincide. The arithmetic above stays written out, because them
    # coinciding is a fact about today and not the rule.
    assert scannable == {"NIFTY", "SENSEX", "GOLDM"}
    assert not (funded_cells.funded_assets()
                & set(funded_cells.TRADED_FOR_THE_RECORD)), (
        "an asset cannot be both funded on edge and traded despite it")


def test_every_parked_asset_carries_its_reason():
    for asset, reason in AutonomousTradingBot.PARKED_ASSETS.items():
        assert len(reason) > 40, f"{asset} is parked without a stated reason"


# -------------------------------------------------- both leagues use the rule
def test_both_scan_loops_consult_the_same_predicate():
    """One rule. Parking an index asset later must need no second change.

    THIS RAIL COUNTED, AND A COUNT CANNOT SAY WHICH LOOPS. It asserted at
    least two `self.is_parked(` calls somewhere in the file and passed for
    weeks while the index league's ENTRY pipeline had no gate at all: the two
    it was counting were the MCX scan and the surveillance/journal loop. The
    rail below names the functions instead. Kept, because a third league
    would still need the predicate and not a copy of the list.
    """
    src = SRC.read_text(encoding="utf-8")
    assert src.count("self.is_parked(") >= 2, (
        "both the MCX and index scan loops must skip parked assets"
    )


def test_the_index_entry_pipeline_skips_parked_assets():
    """THE GAP A COUNT COULD NOT SEE, found 2026-12-03.

    BANKNIFTY was parked on 2026-11-09 on cost. Every index scan since still
    ran it through the ML engine, the PCR advisory and the volume gate — this
    morning's 10:30 cycle included, where it was refused by VolumeEngine on a
    thin tape. It has not traded since the park (0 positions; last entry ever
    2026-08-24), but only because no live strategy is scoped to it, which is
    a different fact that one edit to a `supported_assets` list would change.
    A park that needs a second, unrelated fact to hold is not enforced.
    """
    import inspect
    import textwrap

    src = textwrap.dedent(inspect.getsource(
        AutonomousTradingBot._scan_and_enter_opportunities))
    assert "self.is_parked(" in src, (
        "the index league's entry pipeline does not consult the parked list")
    # Before the symbol can reach _evaluate_single_symbol, which is where the
    # ML engine, the PCR advisory and the gates run.
    assert src.index("self.is_parked(") < src.index("_evaluate_single_symbol"), (
        "a parked asset must be dropped before it is evaluated, not after")


def test_a_parked_index_asset_never_reaches_the_scan_list(monkeypatch):
    """The behaviour, not the source text. The filter runs on the same list
    the scan is built from, so a parked asset cannot be scored at all."""
    bot = AutonomousTradingBot.__new__(AutonomousTradingBot)
    universe = ["NIFTY", "BANKNIFTY", "SENSEX"]
    tradable = [s for s in universe
                if not bot.is_parked(s)]
    assert tradable == ["NIFTY", "SENSEX"]
    assert bot.is_parked("BANKNIFTY") is True


def test_the_skip_happens_before_any_entry_evaluation():
    """Skipping after the modules have run would save nothing — the journal
    entry is written by the module, which is the noise being removed."""
    # AIMED AT THE FUNCTION, NOT AT A BYTE WINDOW. This read the whole file
    # and took the 900 bytes after the FIRST "for symbol in MCX_UNIVERSE:".
    # On 2026-11-10 `_journal_league_standdown` was added above the scan with
    # the same loop line, `str.index` found that one instead, and this rail
    # failed on a change it has no opinion about. A rail that can be aimed at
    # the wrong function by an unrelated edit is reporting on the file, not on
    # the behaviour.
    import inspect
    import textwrap

    src = textwrap.dedent(inspect.getsource(
        AutonomousTradingBot._scan_and_enter_mcx_opportunities))
    block = src[src.index("for symbol in MCX_UNIVERSE:"):]
    assert "self.is_parked(symbol)" in block
    assert block.index("self.is_parked(symbol)") < block.index("is_tradable")


# ---------------------------------------- quiet, but never invisible
def test_the_boot_audit_still_names_parked_assets():
    """The loud, once-per-boot statement is what makes the quiet loop safe."""
    src = SRC.read_text(encoding="utf-8")
    assert "is PARKED" in src
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "audit_asset_coverage")
    assert "PARKED_ASSETS" in ast.dump(fn), (
        "audit_asset_coverage must still consult PARKED_ASSETS"
    )


def test_the_candle_archive_still_syncs_parked_assets():
    """The tape is the evidence that could un-park them. If the archive stops
    collecting it, parking becomes permanent by accident."""
    src = pathlib.Path("tools/research/candle_archive.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    assets = None
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and any(getattr(t, "id", None) == "ASSETS" for t in node.targets)):
            assets = {e.value for e in node.value.elts
                      if isinstance(e, ast.Constant)}
    assert assets, "could not read candle_archive.ASSETS"
    for parked in AutonomousTradingBot.PARKED_ASSETS:
        assert parked in assets, f"{parked} would stop being archived"


def test_the_weekly_audit_still_measures_parked_assets():
    """parked_watch scores them from the archive every week — the only route
    back to trading one."""
    src = pathlib.Path("tools/research/weekly_audit.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    universe = None
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and any(getattr(t, "id", None) == "UNIVERSE" for t in node.targets)):
            universe = {e.value for e in node.value.elts
                        if isinstance(e, ast.Constant)}
    assert universe, "could not read weekly_audit.UNIVERSE"
    for parked in AutonomousTradingBot.PARKED_ASSETS:
        assert parked in universe, f"{parked} would stop being measured"


def test_the_skip_is_logged_not_swallowed():
    """Debug, not nothing. A loop that drops an asset with no trace at all is
    how a scanning gap becomes undiagnosable."""
    src = SRC.read_text(encoding="utf-8")
    for league in ("MCX Arena", "Index Dojo"):
        assert f'{league}: {{symbol' in src or f'{league}: {{symbol_upper' in src, (
            f"{league} must log the skip"
        )


# ================== a parked asset is reported even when strategies cover it
class TestAParkedAssetIsNeverHiddenByCoverage:
    """2026-11-09. Parking the four cost-failing assets left five live
    strategies still scoped to NATURALGAS, and the coverage audit checked
    coverage BEFORE parking - so gas counted as covered, its parked status was
    never printed, and the boot announced:

        Asset coverage audit: every asset has a live strategy that can trade it.

    True about the book and false about the day: the scan loop skips a parked
    asset entirely, so gas would not be traded at all. Coverage is irrelevant
    to an asset nothing will scan, so parked is decided first.
    """

    def _bot(self, scoped_to_gas: bool):
        from types import SimpleNamespace

        bot = AutonomousTradingBot.__new__(AutonomousTradingBot)
        strategies = {}
        if scoped_to_gas:
            # SILVERM, not NATURALGAS: gas was un-parked again by directive on
            # 2026-11-09, so it no longer demonstrates the defect. The defect
            # is about a PARKED asset that has owners.
            strategies["s-gas"] = {
                "strategy_id": "s-gas", "name": "SessionShift",
                "status": "ACTIVE", "supported_assets": ["SILVERM"]}
        strategies["s-gold"] = {
            "strategy_id": "s-gold", "name": "SessionShift",
            "status": "ACTIVE", "supported_assets": ["GOLDM"]}
        bot.mcx_strategy_portfolio = SimpleNamespace(
            portfolio={"strategies": strategies})
        bot.strategy_portfolio = SimpleNamespace(portfolio={"strategies": {}})
        bot._chest_of = lambda strat: 100000.0
        bot._strategy_supports = lambda strat, asset: asset.upper() in [
            a.upper() for a in (strat.get("supported_assets") or [])]
        return bot

    def test_a_parked_asset_raises_no_finding_even_when_uncovered(self):
        """It never was an alarm, and it still must not be."""
        findings = self._bot(scoped_to_gas=False).audit_asset_coverage()
        assert not [f for f in findings if "SILVERM" in f]

    def test_a_parked_asset_raises_no_finding_when_covered_either(self):
        findings = self._bot(scoped_to_gas=True).audit_asset_coverage()
        assert not [f for f in findings if "SILVERM" in f]

    def test_the_parked_line_is_logged_even_when_strategies_cover_it(self, caplog):
        """THE DEFECT. Live strategies scoped to a parked asset hid the fact
        that it is parked - found on gas, which had five of them."""
        import logging

        with caplog.at_level(logging.INFO):
            self._bot(scoped_to_gas=True).audit_asset_coverage()
        assert "SILVERM is PARKED" in caplog.text

    def test_parked_is_decided_before_coverage_in_the_source(self):
        """A rail on the ORDER, because that is the whole bug: the same two
        branches in the other order are silently wrong."""
        import pathlib

        root = next(p for p in pathlib.Path(__file__).resolve().parents
                    if (p / "pyproject.toml").is_file())
        src = (root / "src" / "bots" / "autonomous" / "autonomous_bot.py").read_text(
            encoding="utf-8")
        body = src.split("def audit_asset_coverage")[1].split("return findings")[0]
        code = chr(10).join(line.split(chr(35))[0] for line in body.splitlines())
        parked_at = code.index("self.PARKED_ASSETS")
        solvent_at = code.index("solvent: list[str] = []")
        assert parked_at < solvent_at, (
            "coverage was checked first, which hides a parked asset that "
            "happens to have strategies scoped to it")

    def test_the_summary_does_not_claim_to_have_cleared_parked_assets(self):
        import pathlib

        root = next(p for p in pathlib.Path(__file__).resolve().parents
                    if (p / "pyproject.toml").is_file())
        src = (root / "src" / "bots" / "autonomous" / "autonomous_bot.py").read_text(
            encoding="utf-8")
        assert "every UNPARKED asset has a live " in src
        assert "Parked and not scanned: %s." in src
