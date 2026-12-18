"""Motor de valor: p_final + cuota de la casa -> EV, EV encogido, umbral, stake y bloqueos.

No escribe decisiones (eso es la Fase 4). Solo registra, si `record=True`, los
bloqueos de riesgo nuevos (auditoría). Con `record=False` es un dry-run puro.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import LINELESS_MARKETS, MARKET_SELECTIONS, MarketId, Selection
from footvalue.valuation import calibration as cal
from footvalue.valuation.ev import expected_value, fair_odds
from footvalue.valuation.ledger import LedgerState, ledger_state
from footvalue.valuation.risk import AccountState, Block, account_state, evaluate_blocks
from footvalue.valuation.stake import StakeLimits, StakeResult, propose_stake


@dataclass(frozen=True)
class Candidate:
    market: str
    selection: str
    odds: float
    bookmaker: str
    p_final: float
    league: str
    home_team_id: int | None = None
    away_team_id: int | None = None
    match_key: str | int | None = None  # match_id o clave textual del partido
    line: float | None = None
    p_model: float | None = None
    p_sharp: float | None = None

    def validate(self) -> None:
        m = MarketId(self.market)
        if Selection(self.selection) not in MARKET_SELECTIONS[m]:
            raise ValueError(f"selección '{self.selection}' no válida en {self.market}")
        if (m in LINELESS_MARKETS) != (self.line is None):
            raise ValueError(f"línea incoherente para {self.market}")


@dataclass(frozen=True)
class Assessment:
    candidate: Candidate
    fair_odds: float
    ev: float
    ev_shrunk: float
    shrinkage_source: str
    threshold: float
    threshold_source: str
    stake: StakeResult | None
    blocks: list[Block]
    filters: list[str]
    signal: bool
    bankroll: float
    account: AccountState
    notes: list[str] = field(default_factory=list)

    def summary_lines(self) -> list[str]:
        c = self.candidate
        line = f" {c.line:g}" if c.line is not None else ""
        out = [f"{c.market} · {c.selection}{line} · {c.bookmaker} @ {c.odds:.2f}",
               f"  Cuota justa {self.fair_odds:.3f} (p_final {c.p_final:.4f})"
               + (f" · p_sharp {c.p_sharp:.4f}" if c.p_sharp is not None else "")
               + (f" · p_modelo {c.p_model:.4f}" if c.p_model is not None else ""),
               f"  EV sin encoger {self.ev:+.2%} · EV encogido {self.ev_shrunk:+.2%} "
               f"[{self.shrinkage_source}]",
               f"  Umbral {self.threshold:.2%} [{self.threshold_source}]",
               f"  Bankroll {self.bankroll:,.2f} €".replace(",", "X").replace(".", ",").replace("X", "."),
               ]
        if self.account.status != "normal":
            out.append(f"  Cuenta {self.account.bookmaker}: {self.account.status}"
                       + (f" (máx. {self.account.max_stake:.2f} €)" if self.account.max_stake else ""))
        if self.stake is not None:
            out.append(f"  Stake sugerido {self.stake.stake:.2f} € — {self.stake.reason}")
        for f in self.filters:
            out.append(f"  Filtro: {f}")
        for b in self.blocks:
            out.append(f"  BLOQUEO: {b.reason}")
        for n in self.notes:
            out.append(f"  Nota: {n}")
        out.append("  >>> SEÑAL: APOSTAR" if self.signal else "  >>> SEÑAL: NO APOSTAR")
        return out


def _limits(config: AppConfig, ledger: LedgerState, cand: Candidate,
            account: AccountState) -> StakeLimits:
    s = config.staking
    br = ledger.bankroll
    remaining = {
        "exposición_diaria": br * s.max_daily_exposure_pct - ledger.staked_today,
        "liga": br * s.max_exposure_per_league_pct - ledger.open_by["league"].get(cand.league, 0.0),
        "mercado": br * s.max_exposure_per_market_pct - ledger.open_by["market"].get(cand.market, 0.0),
    }
    if cand.match_key is not None:
        remaining["partido"] = (br * s.max_exposure_per_match_pct
                                - ledger.open_by["match"].get(cand.match_key, 0.0))
    for side, team in (("equipo_local", cand.home_team_id), ("equipo_visitante", cand.away_team_id)):
        if team is not None:
            remaining[side] = br * s.max_exposure_per_team_pct - ledger.open_by["team"].get(team, 0.0)
    if account.max_stake is not None:
        remaining["límite_cuenta"] = account.max_stake
    return StakeLimits(bankroll=br, kelly_fraction=s.kelly_fraction, max_stake_pct=s.max_stake_pct,
                       min_stake=s.min_stake, rounding=s.stake_rounding, remaining=remaining)


def assess(cand: Candidate, config: AppConfig, conn: sqlite3.Connection, now: datetime, *,
           calibration: dict | None, recent_clv: list[float] | None = None, record: bool = True,
           run_id: str | None = None) -> Assessment:
    cand.validate()
    mcfg = config.market(MarketId(cand.market))
    commission = {b.id: b.exchange_commission for b in config.bookmakers.operating}.get(cand.bookmaker)
    notes = []
    if commission is None:
        notes.append(f"'{cand.bookmaker}' no está en bookmakers.operating: comisión 0")
        commission = 0.0

    ev = expected_value(cand.p_final, cand.odds, commission)
    shrink = cal.shrinkage_for(calibration, cand.market, cand.odds, config)
    ev_shrunk = shrink.apply(ev)
    threshold, thr_source = cal.threshold_for(calibration, cand.market, config)

    ledger = ledger_state(conn, config, now)
    account = account_state(conn, cand.bookmaker, now)
    blocks = evaluate_blocks(conn, config, ledger, now, account, recent_clv or [], record, run_id)

    filters = []
    if not mcfg.betting_enabled:
        filters.append(f"mercado {cand.market} desactivado para apostar (betting_enabled = false)")
    if not mcfg.min_odds <= cand.odds <= mcfg.max_odds:
        filters.append(f"cuota {cand.odds:.2f} fuera del rango [{mcfg.min_odds}, {mcfg.max_odds}]")
    signal_ev = ev_shrunk if config.value.signal_on == "shrunk" else ev
    if signal_ev < threshold:
        filters.append(f"EV {'encogido' if config.value.signal_on == 'shrunk' else ''} "
                       f"{signal_ev:+.2%} < umbral {threshold:.2%}".replace("  ", " "))

    stake = propose_stake(cand.p_final, cand.odds, _limits(config, ledger, cand, account), commission)
    if blocks or filters:
        stake = StakeResult(0.0, stake.kelly_full, stake.kelly_stake, stake.binding, stake.caps,
                            "sin stake: " + "; ".join([b.reason for b in blocks] + filters))
    signal = not blocks and not filters and stake.stake > 0
    return Assessment(cand, fair_odds(cand.p_final), ev, ev_shrunk, shrink.source, threshold,
                      thr_source, stake, blocks, filters, signal, ledger.bankroll, account, notes)
