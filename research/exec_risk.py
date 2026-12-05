"""News penalty v3, development (exploratory): RESEARCH_TRACKER §6 "NEWS PENALTY V3 — development begins" (2026-12-05).

The live risk penalty subtracts a time-window amount from every gap's confidence. On the C44 cloud sample it lowered
the still-crossed AUC (0.960 -> 0.956), and a fitted model found no information in the news inputs for that outcome.
This module tests a different idea against a different outcome:

  outcome   *tradable after a delay*: at the first quotes of both venues received >= DELAY_MS after the gap's first
            detection (TrueFX quotes only if their exchange timestamp is after the detection), the unusual gap
            (quoted difference minus the detector's usual offset at detection) still exceeds the fees
            ($5 per $1M per leg, both legs). Also the realised unusual edge, in pips.
  score     *execution risk*: z = (gap - fee) / (sigma * multiplier), where sigma is the pair's recent volatility
            per poll and the multiplier grows with extreme news activity, the release minute and a lag check;
            P(tradable) = sigmoid(w0 + w1 z + w2 logit(detector)), with a handful of parameters fitted.

Development data only: cloud recordings up to 2026-12-04 21:00 UTC and the laptop's recordings. Cloud data from
2026-12-06 22:00 UTC onward is reserved for the confirmatory test and is refused here.

  python -m research.exec_risk --cloud C:/Users/xyreo/arbex/cloud_data --laptop C:/Users/xyreo/arbex/retail/recordings
"""
from __future__ import annotations

import argparse
import json
import math
import pickle
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

DEV_START = datetime(2026, 11, 21, 12, 43, tzinfo=UTC)
DEV_END = datetime(2026, 12, 4, 21, 0, tzinfo=UTC)
RESERVED_FROM = datetime(2026, 12, 6, 22, 0, tzinfo=UTC)
DELAY_MS = 2600                 # about two polls (owner's choice)
MAX_WAIT_MS = 15_000            # no fresh quote within this after the delay: not evaluable
EPISODE_TOL_MS = 3000           # detections of the same pair and direction closer than this are one gap
LAG_LOOKBACK_MS = 3000
LAG_MIN_MOVE_PIPS = 3.0
LAG_MAX_SHARE = 0.2
VOL_WINDOW_MS = 300_000
FEE_USD_PER_M_PER_LEG = 5.0
STALE_MS = 10_000
ARTIFACTS = Path(__file__).resolve().parent / "artifacts"


def pip_size(sym: str) -> float:
    return 0.01 if sym.endswith("JPY") else 0.0001


def fee_pips(sym: str, price: float) -> float:
    """Both legs' fees in pips of the pair: $5 per $1M per leg, a pip on $1M worth $100 (XXX/USD) or $100/price."""
    pip_value = 1e6 * pip_size(sym) * (1.0 if sym.endswith("USD") else 1.0 / price)
    return 2 * FEE_USD_PER_M_PER_LEG / pip_value


def provider_of(source: str | None) -> str:
    parts = str(source or "").split("_")
    return parts[1] if len(parts) > 2 else str(source)


@dataclass
class Series:
    t: np.ndarray      # receipt time, ms
    bid: np.ndarray
    ask: np.ndarray
    ex: np.ndarray     # exchange time, ms (nan if the venue sends none)

    @property
    def mid(self) -> np.ndarray:
        return (self.bid + self.ask) / 2


def _guard(day: Path, cloud: bool) -> bool:
    try:
        d = datetime.strptime(day.name, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        return False
    if cloud and d >= RESERVED_FROM.replace(hour=0, minute=0):
        return False
    return True


def load_quotes(day_dirs, start_ms: int, end_ms: int) -> dict[tuple[str, str], Series]:
    raw: dict[tuple[str, str], list] = defaultdict(list)
    for day in day_dirs:
        p = day / "spot.jsonl"
        if not p.exists():
            continue
        with p.open(encoding="utf-8") as fh:
            for line in fh:
                if '"recv_ts_ms"' not in line:
                    continue
                try:
                    q = json.loads(line)
                except ValueError:
                    continue
                t = q.get("recv_ts_ms")
                if t is None or not (start_ms <= t < end_ms) or q.get("bid") is None or q.get("ask") is None:
                    continue
                ex = q.get("exchange_ts_ms")
                raw[(q.get("symbol"), q.get("provider"))].append((t, q["bid"], q["ask"], ex if ex is not None else math.nan))
    out = {}
    for k, v in raw.items():
        a = np.array(sorted(v), dtype=float)
        out[k] = Series(a[:, 0], a[:, 1], a[:, 2], a[:, 3])
    return out


def load_opportunities(day_dirs, start_ms: int, end_ms: int) -> list[dict]:
    out = []
    for day in day_dirs:
        p = day / "opportunities.jsonl"
        if not p.exists():
            continue
        with p.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                ts = o.get("timestamp_ms")
                if ts is None or not (start_ms <= ts < end_ms) or o.get("raw_confidence_score") is None:
                    continue
                out.append(o)
    out.sort(key=lambda o: o["timestamp_ms"])
    return out


def first_detections(opps: list[dict], tol_ms: int = EPISODE_TOL_MS) -> list[dict]:
    """One row per gap: the first detection of each run of same-pair, same-direction detections."""
    last: dict[tuple, int] = {}
    current: dict[tuple, dict] = {}
    eps = []
    for o in opps:
        key = ((o.get("symbols") or ["?"])[0], o.get("buy_source"), o.get("sell_source"))
        ts = int(o["timestamp_ms"])
        if key in last and ts - last[key] <= tol_ms:
            last[key] = ts
            current[key]["n"] += 1
            continue
        last[key] = ts
        current[key] = {"o": o, "n": 1}
        eps.append(current[key])
    return eps


def value_at(s: Series, t: float, *, stale_ms: int = STALE_MS):
    """Index of the last quote received at or before t, if it is at most stale_ms old."""
    i = int(np.searchsorted(s.t, t, side="right")) - 1
    return i if i >= 0 and t - s.t[i] <= stale_ms else None


def fresh_after(s: Series, t0: float, delay_ms: int = DELAY_MS, max_wait_ms: int = MAX_WAIT_MS):
    """First quote received >= t0 + delay whose exchange time (when the venue sends one) is after t0."""
    i = int(np.searchsorted(s.t, t0 + delay_ms, side="left"))
    while i < len(s.t) and s.t[i] <= t0 + delay_ms + max_wait_ms:
        if math.isnan(s.ex[i]) or s.ex[i] > t0:
            return i
        i += 1
    return None


def gap_row(ep: dict, quotes: dict[tuple[str, str], Series], delay_ms: int = DELAY_MS) -> dict | None:
    o = ep["o"]
    sym = (o.get("symbols") or ["?"])[0]
    pip = pip_size(sym)
    bv, sv = provider_of(o.get("buy_source")), provider_of(o.get("sell_source"))
    B, S = quotes.get((sym, bv)), quotes.get((sym, sv))
    det = o.get("details") or {}
    buy_ask = det.get("buy_ask", o.get("buy_price"))
    sell_bid = det.get("sell_bid", o.get("sell_price"))
    if B is None or S is None or buy_ask is None or sell_bid is None:
        return None
    t0 = float(o["timestamp_ms"])
    gap = float(o.get("estimated_profit_pips") or 0.0)
    full = (sell_bid - buy_ask) / pip
    usual = full - gap
    fee = fee_pips(sym, (buy_ask + sell_bid) / 2)
    # outcome
    ib, is_ = fresh_after(B, t0, delay_ms), fresh_after(S, t0, delay_ms)
    if ib is None or is_ is None:
        return None
    edge = (S.bid[is_] - B.ask[ib]) / pip - usual
    # features, from quotes at or before t0 only
    def move(s):
        a, b = value_at(s, t0 - LAG_LOOKBACK_MS), value_at(s, t0)
        return abs(s.mid[b] - s.mid[a]) / pip if a is not None and b is not None else math.nan
    mb, ms = move(B), move(S)
    lag = False
    if not (math.isnan(mb) or math.isnan(ms)):
        hi, lo = max(mb, ms), min(mb, ms)
        lag = hi >= LAG_MIN_MOVE_PIPS and lo <= LAG_MAX_SHARE * hi
    ref = quotes.get((sym, "truefx")) or S
    j0, j1 = int(np.searchsorted(ref.t, t0 - VOL_WINDOW_MS)), int(np.searchsorted(ref.t, t0, side="right"))
    d = np.diff(ref.mid[j0:j1]) / pip
    sigma = float(np.std(d)) if len(d) >= 20 else math.nan
    jt = value_at(ref, t0)
    age_ref = float(t0 - ref.ex[jt]) if jt is not None and not math.isnan(ref.ex[jt]) else math.nan
    snap = o.get("semantic_snapshot") or {}
    rc = snap.get("risk_channel") or {}
    inp = rc.get("inputs") or {}
    rp = inp.get("release_proximity") or None
    rel_min = math.nan
    if isinstance(rp, dict) and rp.get("minutes") is not None:
        rel_min = float(rp["minutes"]) * (-1 if str(rp.get("phase", "")).startswith("pre") else 1)
    return {
        "ts": int(t0), "day": datetime.fromtimestamp(t0 / 1000, UTC).date().isoformat(), "pair": sym,
        "buy": bv, "sell": sv, "n_detections": ep["n"],
        "det": float(o["raw_confidence_score"]), "adj": float(o.get("confidence_score") or 0.0),
        "pen": float(rc.get("penalty") or 0.0), "gap": gap, "usual": usual, "fee": fee,
        "spread_b": float(det.get("buy_spread") or 0.0) / pip, "spread_s": float(det.get("sell_spread") or 0.0) / pip,
        "move_b": mb, "move_s": ms, "lag": bool(lag), "sigma": sigma, "age_ref_ms": age_ref,
        "ratio": inp.get("risk_ratio"), "exp_move_bps": inp.get("expected_move_bps"), "rel_min": rel_min,
        "hour": datetime.fromtimestamp(t0 / 1000, UTC).hour,
        "edge_after": float(edge), "tradable": bool(edge > fee), "wait_ms": float(max(B.t[ib], S.t[is_]) - t0),
    }


def build(root: Path, *, cloud: bool, start: datetime, end: datetime) -> list[dict]:
    if cloud and end > DEV_END:
        raise SystemExit(f"cloud data after {DEV_END.isoformat()} is reserved for the confirmatory test")
    days = sorted(d for d in root.iterdir() if d.is_dir() and _guard(d, cloud))
    s_ms, e_ms = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    quotes = load_quotes(days, s_ms - VOL_WINDOW_MS, e_ms + DELAY_MS + MAX_WAIT_MS)
    eps = first_detections(load_opportunities(days, s_ms, e_ms))
    rows = [r for r in (gap_row(e, quotes) for e in eps) if r is not None]
    return rows


# ------------------------------------------------------------------------------------------------- scores
def _arr(rows, k, fill=math.nan):
    return np.array([fill if r[k] is None else r[k] for r in rows], dtype=float)


def design(rows):
    det = np.clip(_arr(rows, "det"), 1e-3, 1 - 1e-3)
    gap, fee = _arr(rows, "gap"), _arr(rows, "fee")
    sigma = _arr(rows, "sigma")
    sigma = np.where(np.isnan(sigma), np.nanmedian(sigma), sigma)
    ratio = _arr(rows, "ratio", 1.0)
    ratio = np.where(np.isnan(ratio), 1.0, ratio)
    rel = _arr(rows, "rel_min")
    rel_minute = (~np.isnan(rel)) & (np.abs(rel) <= 1.0)
    lag = np.array([r["lag"] for r in rows], dtype=float)
    return {"logit_det": np.log(det / (1 - det)), "gap_net": gap - fee, "sigma": np.maximum(sigma, 0.05) * math.sqrt(2),
            "news": np.maximum(0.0, np.log(np.maximum(ratio, 1e-6))), "extreme": (ratio >= 3.0).astype(float),
            "rel_minute": rel_minute.astype(float), "lag": lag}


def exec_risk_logit(p, X, *, news: bool = True):
    """p = [w0, w1, w2, a_news, b_extreme, c_release, d_lag]; the multiplier only widens the expected move."""
    w0, w1, w2, a, b, c, dl = p
    if not news:
        a = b = c = 0.0
    mult = np.exp(np.abs(a) * X["news"] + np.abs(b) * X["extreme"] + np.abs(c) * X["rel_minute"] + np.abs(dl) * X["lag"])
    z = X["gap_net"] / (X["sigma"] * mult)
    return w0 + w1 * z + w2 * X["logit_det"]


def fit_exec_risk(X, y, *, news: bool = True):
    from scipy.optimize import minimize
    def nll(p):
        s = exec_risk_logit(p, X, news=news)
        return float(np.mean(np.logaddexp(0, s) - y * s))
    best = None
    for start in ([0.0, 1.0, 1.0, 0.3, 0.3, 0.3, 0.3], [1.0, 0.5, 0.5, 0.0, 1.0, 1.0, 1.0]):
        r = minimize(nll, np.array(start), method="L-BFGS-B")
        if best is None or r.fun < best.fun:
            best = r
    return best.x


READABLE_NAMES = ["z = (gap - fee) / sigma", "buy venue jumped (pips / sigma)", "sell venue jumped (pips / sigma)",
                  "spreads (pips)", "TrueFX quote age (s)", "log gap", "GBPUSD", "USDCHF", "USDJPY"]


def readable_matrix(rows, *, news: bool = False):
    """The readable candidate (added 2026-12-05 after the first development run): a logistic score on a few
    gap-specific terms. Clipped so one odd quote cannot dominate."""
    sig = _arr(rows, "sigma")
    sig = np.where(np.isnan(sig), np.nanmedian(sig), np.maximum(sig, 0.05))
    gap, fee = _arr(rows, "gap"), _arr(rows, "fee")
    mb, ms = np.nan_to_num(_arr(rows, "move_b")), np.nan_to_num(_arr(rows, "move_s"))
    age = np.nan_to_num(_arr(rows, "age_ref_ms"), nan=1500.0) / 1000
    pair = np.array([r["pair"] for r in rows])
    cols = [np.clip((gap - fee) / sig, -5, 10), np.clip(mb / sig, 0, 20), np.clip(ms / sig, 0, 20),
            np.clip(_arr(rows, "spread_b") + _arr(rows, "spread_s"), 0, 20), np.clip(age, 0, 10),
            np.log(np.maximum(gap, 0.05))] + [(pair == p).astype(float) for p in ("GBPUSD", "USDCHF", "USDJPY")]
    if news:
        ratio = np.nan_to_num(_arr(rows, "ratio", 1.0), nan=1.0)
        rel = _arr(rows, "rel_min")
        cols += [np.log(np.maximum(ratio, 0.1)), ((~np.isnan(rel)) & (np.abs(rel) <= 1.0)).astype(float)]
    return np.column_stack(cols)


def fit_readable(F, y):
    from sklearn.linear_model import LogisticRegression
    mu, sd = F.mean(0), F.std(0) + 1e-9
    m = LogisticRegression(max_iter=3000).fit((F - mu) / sd, y)
    return {"mean": mu.tolist(), "sd": sd.tolist(), "coef": m.coef_[0].tolist(), "intercept": float(m.intercept_[0])}


def readable_logit(model, F):
    return ((F - np.array(model["mean"])) / np.array(model["sd"])) @ np.array(model["coef"]) + model["intercept"]


def feature_matrix(rows, *, news: bool):
    cols = ["det", "gap", "usual", "spread_b", "spread_s", "move_b", "move_s", "sigma", "age_ref_ms", "hour"]
    if news:
        cols += ["ratio", "exp_move_bps", "rel_min"]
    X = np.column_stack([_arr(rows, c) for c in cols] + [np.array([r["lag"] for r in rows], float)]
                        + [np.array([r["pair"] == p for r in rows], float) for p in ("EURUSD", "GBPUSD", "USDCHF", "USDJPY")])
    return X


def auc(score, y):
    from scipy.stats import rankdata
    y = np.asarray(y, bool)
    n1, n0 = y.sum(), (~y).sum()
    if n1 == 0 or n0 == 0:
        return None
    r = rankdata(score)
    return float((r[y].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def leave_one_day_out(rows, fit_predict):
    days = np.array([r["day"] for r in rows])
    pred = np.full(len(rows), np.nan)
    for d in np.unique(days):
        te = days == d
        if te.all():
            continue
        pred[te] = fit_predict(~te, te)
    return pred


def evaluate(rows, *, draws: int = 1000, seed: int = 20261205) -> dict:
    from sklearn.ensemble import HistGradientBoostingClassifier
    y = np.array([r["tradable"] for r in rows], dtype=float)
    X = design(rows)
    det = _arr(rows, "det")
    ratio = _arr(rows, "ratio", 1.0)
    ratio = np.where(np.isnan(ratio), 1.0, ratio)
    rel = _arr(rows, "rel_min")
    rel_w = ((~np.isnan(rel)) & (rel >= -15) & (rel <= 10)).astype(float)
    scores = {"detector": det, "recorded_adjusted": _arr(rows, "adj"),
              "retail_ui_penalty": det - 0.06 * np.clip((ratio - 1.5) / 1.5, 0, 1) - 0.03 * rel_w}
    fitted = {}
    for name, news in (("exec_risk", True), ("exec_risk_no_news", False)):
        def fp(tr, te, news=news):
            sub = {k: v[tr] for k, v in X.items()}
            p = fit_exec_risk(sub, y[tr], news=news)
            return exec_risk_logit(p, {k: v[te] for k, v in X.items()}, news=news)
        scores[name] = leave_one_day_out(rows, fp)
        fitted[name] = [float(v) for v in fit_exec_risk(X, y, news=news)]
    for name, news in (("readable", False), ("readable_with_news", True)):
        F = readable_matrix(rows, news=news)
        scores[name] = leave_one_day_out(rows, lambda tr, te, F=F: readable_logit(fit_readable(F[tr], y[tr]), F[te]))
        fitted[name] = fit_readable(F, y)
    for name, news in (("ceiling_gbm", True), ("ceiling_gbm_no_news", False)):
        F = feature_matrix(rows, news=news)
        def fp(tr, te, F=F):
            m = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.05, max_leaf_nodes=31, random_state=0)
            return m.fit(F[tr], y[tr]).predict_proba(F[te])[:, 1]
        scores[name] = leave_one_day_out(rows, fp)
    days = np.array([r["day"] for r in rows])
    udays = np.unique(days)
    idx = {d: np.flatnonzero(days == d) for d in udays}
    rng = np.random.default_rng(seed)
    point = {k: auc(v, y) for k, v in scores.items()}
    diffs = defaultdict(list)
    for _ in range(draws):
        pick = np.concatenate([idx[d] for d in rng.choice(udays, len(udays), replace=True)])
        base = auc(scores["detector"][pick], y[pick])
        for k, v in scores.items():
            if k != "detector":
                a = auc(v[pick], y[pick])
                if a is not None and base is not None:
                    diffs[k].append(a - base)
    ci = {k: [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))] for k, v in diffs.items()}
    edge = _arr(rows, "edge_after")
    fee = _arr(rows, "fee")
    top = {}
    for k, v in scores.items():
        order = np.argsort(-v)
        for frac in (0.2, 0.5):
            sel = order[: max(1, int(len(v) * frac))]
            top[f"{k}@top{int(frac * 100)}"] = {"tradable": float(y[sel].mean()), "net_edge_pips": float(np.mean(edge[sel] - fee[sel]))}
    return {"n": len(rows), "days": len(udays), "tradable_share": float(y.mean()),
            "mean_net_edge_pips": float(np.mean(edge - fee)), "auc": point, "auc_minus_detector_ci95": ci,
            "top_share": top, "fitted_exec_risk_params_all_days": fitted}


def transfer(train: list[dict], test: list[dict]) -> dict:
    """Fit on one recorder (all its days), score the other: the laptop is a second network and code version."""
    from sklearn.ensemble import HistGradientBoostingClassifier
    ytr = np.array([r["tradable"] for r in train], float)
    yte = np.array([r["tradable"] for r in test], float)
    p = fit_exec_risk(design(train), ytr, news=False)
    readable = fit_readable(readable_matrix(train), ytr)
    gbm = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.05, max_leaf_nodes=31, random_state=0)
    gbm.fit(feature_matrix(train, news=False), ytr)
    return {"n_test": len(test), "auc": {
        "detector": auc(_arr(test, "det"), yte),
        "exec_risk_no_news": auc(exec_risk_logit(p, design(test), news=False), yte),
        "readable": auc(readable_logit(readable, readable_matrix(test)), yte),
        "ceiling_gbm_no_news": auc(gbm.predict_proba(feature_matrix(test, news=False))[:, 1], yte)}}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cloud", type=Path, required=True)
    ap.add_argument("--laptop", type=Path)
    ap.add_argument("--cache", type=Path, default=Path(r"C:\Users\xyreo\arbex\analysis\exec_risk"))
    ap.add_argument("--out", type=Path, default=ARTIFACTS / "exec_risk_dev.json")
    a = ap.parse_args(argv)
    a.cache.mkdir(parents=True, exist_ok=True)
    report = {"framing": "news penalty v3 development, exploratory (tracker §6, 2026-12-05); no decision weight",
              "generated_at": datetime.now(UTC).isoformat(), "delay_ms": DELAY_MS}
    datasets: dict[str, list] = {}
    for name, root, cloud, start, end in (("cloud_dev", a.cloud / "recordings", True, DEV_START, DEV_END),
                                         ("laptop_check", a.laptop, False, datetime(2026, 11, 1, tzinfo=UTC),
                                          datetime(2026, 12, 5, tzinfo=UTC))):
        if root is None:
            continue
        cache = a.cache / f"{name}_rows.pkl"
        if cache.exists():
            rows = pickle.load(open(cache, "rb"))
        else:
            rows = build(root, cloud=cloud, start=start, end=end)
            pickle.dump(rows, open(cache, "wb"))
        print(f"{name}: {len(rows):,} gaps", flush=True)
        report[name] = evaluate(rows)
        datasets[name] = rows
    if "cloud_dev" in datasets and "laptop_check" in datasets:
        report["transfer_cloud_to_laptop"] = transfer(datasets["cloud_dev"], datasets["laptop_check"])
    a.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
