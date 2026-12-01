# fx_monte_carlo.py
# updated: strict YAML configuration loading + ticker suffix formatting
"""
FX MONTE CARLO ENGINE — DAILY & WEEKLY
======================================

Usage:
    python fx_monte_carlo.py            # default: D (Daily)
    python fx_monte_carlo.py D          # Daily
    python fx_monte_carlo.py W          # Weekly
    python fx_monte_carlo.py M          # Monthly
    python fx_monte_carlo.py -d         # Daily
    python fx_monte_carlo.py -w         # Weekly
    python fx_monte_carlo.py -m         # Monthly

The default timeframe is D (Daily). All results are saved into a single
``mc_results/`` directory; filenames already encode the timeframe, e.g.
``mc_D_all_pairs_YYYYMMDD_HHMM.json`` vs ``mc_W_all_pairs_YYYYMMDD_HHMM.json``.
"""

import os
import sys
import json
import argparse
import logging
import urllib.error
import urllib.parse
import urllib.request
import hashlib
import yaml
import numpy as np
import pandas as pd
import yfinance as yf

from datetime import datetime, timezone
from pathlib import Path

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger(__name__)


# ==========================================
# PATH / IMPORTS
# ==========================================

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

try:
    from fib_mc_segment import segment_mc_data
except ImportError as exc:
    logger.exception("Unable to import Fibonacci segmentation")
    raise

try:
    from prob_mc_segment import build_distribution, segment_prob_data
except ImportError as exc:
    logger.exception("Unable to import probability annotation")
    raise

try:
    from utils.mc_loader_local import (
        log_mc_observation,
        resolve_pending_mc_observations,
    )
except ImportError:
    log_mc_observation = None
    resolve_pending_mc_observations = None

# Optional daily audit report (read-only; never blocks the MC run).
try:
    from audit_report import write_audit_report
except ImportError:
    write_audit_report = None

# ==========================================
# 📄 YAML DATA LOADING (STRICT)
# ==========================================

YAML_FILE = BASE_DIR / "mc_data.yml"

if not YAML_FILE.is_file():
    print(f"❌ Configuration file not found: {YAML_FILE}")
    sys.exit(1)

try:
    with open(YAML_FILE, "r", encoding="utf-8") as f:
        mc_config = yaml.safe_load(f)
    if not isinstance(mc_config, dict):
        raise ValueError("YAML root must be a dictionary.")
except Exception as e:
    print(f"❌ Failed to parse {YAML_FILE}: {e}")
    sys.exit(1)

# Extract parameters strictly from YAML
try:
    RAW_PAIRS = mc_config["pairs"]
    PAIRS = [p if p.endswith("=X") else f"{p}=X" for p in RAW_PAIRS]
    SIMULATIONS = int(mc_config["simulations"])
    CONFIDENCE = float(mc_config["confidence"])
    STUDENT_T_DF = int(mc_config["student_t_df"])
    DAILY_LOOKBACK = int(mc_config["daily_lookback"])
    DAILY_FORECAST = int(mc_config["daily_forecast"])
    WEEKLY_LOOKBACK = int(mc_config["weekly_lookback"])
    WEEKLY_FORECAST = int(mc_config["weekly_forecast"])
    MONTHLY_LOOKBACK = int(mc_config["monthly_lookback"])
    MONTHLY_FORECAST = int(mc_config["monthly_forecast"])
except KeyError as e:
    print(f"❌ Missing required parameter in {YAML_FILE}: {e}")
    sys.exit(1)
except Exception as e:
    print(f"❌ Invalid value in {YAML_FILE}: {e}")
    sys.exit(1)

MAX_HISTORY_FILES = mc_config.get("max_history_files", 100)

# ── 周线异常周降权参数（仅作用于 W 侧样本生成；用 .get 兜底以兼容旧 YAML）──────
WEEKLY_OUTLIER_DETECT = bool(mc_config.get("weekly_outlier_detect", True))
WEEKLY_Z_THRESHOLD = float(mc_config.get("weekly_z_threshold", 2.5))
WEEKLY_OUTLIER_WEIGHT = float(mc_config.get("weekly_outlier_weight", 0.3))
WEEKLY_EXTREME_WEIGHT = float(mc_config.get("weekly_extreme_weight", 0.5))

# 连续极端段判据（需求固定值，不做配置）
WEEKLY_EXTREME_Z = 2.0        # 连续段内每周需超过的 |Z|
WEEKLY_EXTREME_RUN = 4        # 连续周数
# 局部基线滚动窗口（周）：52 ≈ 一年。用局部基线而非全局基线，
# 避免 2022 等极端段自身抬高全局 std 从而"自我掩盖"。
WEEKLY_ROLLING_WINDOW = 52
WEEKLY_ROLLING_MIN_PERIODS = 26

# 区间宽度合理性预警阈值（仅预警，不静默截断）
W_RANGE_SIDE_WARN_PCT = 6.0   # 4 周单侧区间宽度
W_ANN_VOL_WARN_PCT = 18.0     # 年化波动率


# ==========================================
# ⚙️ ARG PARSE
# ==========================================

parser = argparse.ArgumentParser(
    description="FX Monte Carlo Engine (default timeframe: D — Daily)",
    formatter_class=argparse.RawDescriptionHelpFormatter,
    epilog="""Examples:
  python fx_monte_carlo.py            # default: D (Daily)
  python fx_monte_carlo.py D          # Daily
  python fx_monte_carlo.py W          # Weekly
  python fx_monte_carlo.py M          # Monthly
  python fx_monte_carlo.py -d         # Daily
  python fx_monte_carlo.py -w         # Weekly
  python fx_monte_carlo.py -m         # Monthly
""",
)

tf_group = parser.add_argument_group("Timeframe Selection (default: D)")
tf_group.add_argument(
    "timeframe_pos",
    nargs="?",
    default="D",
    choices=["D", "W", "M", "d", "w", "m"],
    help="Timeframe: D (Daily, default), W (Weekly), or M (Monthly)",
)
tf_group.add_argument(
    "-d",
    "--daily",
    action="store_true",
    help="Execute Daily timeframe",
)
tf_group.add_argument(
    "-w",
    "--weekly",
    action="store_true",
    help="Execute Weekly timeframe",
)
tf_group.add_argument(
    "-m",
    "--monthly",
    action="store_true",
    help="Execute Monthly timeframe",
)

args = parser.parse_args()

# Resolve timeframe input — default to D (Daily) when nothing is given
if args.daily:
    TF = "D"
elif args.weekly:
    TF = "W"
elif args.monthly:
    TF = "M"
elif args.timeframe_pos:
    TF = args.timeframe_pos.upper()
else:
    TF = "D"


# ==========================================
# TIMEFRAME ROUTING & SINGLE RESULTS DIRECTORY
# ==========================================

TIMEFRAME_CONFIG = {
    "D": {
        "yf_interval": "1d",
        "yf_period": "1y",
        "lookback": DAILY_LOOKBACK,
        "forecast": DAILY_FORECAST,
        "periods_year": 252,
        "report_title": "FX DAILY MONTE CARLO UPDATE",
    },
    "W": {
        "yf_interval": "1wk",
        "yf_period": "5y",
        "lookback": WEEKLY_LOOKBACK,
        "forecast": WEEKLY_FORECAST,
        "periods_year": 52,
        "report_title": "FX WEEKLY MONTE CARLO UPDATE",
    },
    "M": {
        "yf_interval": "1mo",
        "yf_period": "10y",
        "lookback": MONTHLY_LOOKBACK,
        "forecast": MONTHLY_FORECAST,
        "periods_year": 12,
        "report_title": "FX MONTHLY MONTE CARLO UPDATE",
    },
}

TF_CFG = TIMEFRAME_CONFIG[TF]

# All timeframes share one directory. The filename already encodes the
# timeframe (mc_D_*/mc_W_*), so results no longer need separate folders.
RESULTS_DIR = BASE_DIR / "mc_results"
RESULTS_DIR.mkdir(exist_ok=True, parents=True)


# ==========================================
# 📥 DATA FETCH
# ==========================================
def fetch_data(pair: str) -> pd.DataFrame:
    interval = TF_CFG["yf_interval"]
    period = TF_CFG["yf_period"]
    lookback = TF_CFG["lookback"]

    try:
        df = yf.download(
            pair,
            period=period,
            interval=interval,
            progress=False,
            auto_adjust=False,
        )

        if df.empty:
            return pd.DataFrame()

        if isinstance(df.columns, pd.MultiIndex):
            try:
                df.columns = df.columns.get_level_values(0)
            except Exception:
                pass

        required = ["Open", "High", "Low", "Close"]
        if not all(c in df.columns for c in required):
            return pd.DataFrame()

        df = df[required].dropna()
        if len(df) < lookback:
            return pd.DataFrame()

        return df

    except Exception as e:
        print(f"❌ Data failed {pair} [{TF}]: {e}")
        return pd.DataFrame()


# ==========================================
# 🧠 MONTE CARLO ENGINE
# ==========================================

def weekly_outlier_weights(log_returns: np.ndarray):
    """按滚动局部基线识别异常周 / 连续极端段，返回逐周权重与标记（仅 W 侧）。

    规则（需求 §2）：
      * 单周对数收益 r_t = ln(close_t / close_{t-1})
      * 以滚动窗口(周)的局部均值/标准差计算 |Z| = |r_t − mean| / std
      * |Z| > weekly_z_threshold      → weight = weekly_outlier_weight，is_outlier=True
      * 连续 WEEKLY_EXTREME_RUN 周 |Z| > WEEKLY_EXTREME_Z → weight = weekly_extreme_weight，is_extreme=True
      * 其余周                            → weight = 1.0

    只降权、不删除：原始收益序列不被修改，权重默认 1.0。
    ``weekly_outlier_detect=False`` 时权重恒 1.0、无任何标记（等价旧行为）。
    """
    n = int(log_returns.size)
    weights = np.ones(n, dtype=float)
    is_outlier = np.zeros(n, dtype=bool)
    is_extreme = np.zeros(n, dtype=bool)

    if n < 2:
        return weights, is_outlier, is_extreme

    series = pd.Series(log_returns)
    rolling = series.rolling(
        window=WEEKLY_ROLLING_WINDOW, min_periods=WEEKLY_ROLLING_MIN_PERIODS
    )
    rm = rolling.mean().to_numpy(dtype=float)
    rs = rolling.std(ddof=0).to_numpy(dtype=float)
    valid = np.isfinite(rm) & np.isfinite(rs) & (rs > 0.0)

    z_abs = np.zeros(n, dtype=float)
    z_abs[valid] = np.abs(log_returns[valid] - rm[valid]) / rs[valid]

    if not WEEKLY_OUTLIER_DETECT:
        return weights, is_outlier, is_extreme

    is_outlier = valid & (z_abs > WEEKLY_Z_THRESHOLD)

    # 连续 WEEKLY_EXTREME_RUN 周 |Z| > WEEKLY_EXTREME_Z → 整段标记为极端
    extreme_flags = valid & (z_abs > WEEKLY_EXTREME_Z)
    k = WEEKLY_EXTREME_RUN
    if n >= k:
        csum = np.concatenate([[0], np.cumsum(extreme_flags.astype(int))])
        for i in range(n - k + 1):
            if csum[i + k] - csum[i] == k:
                is_extreme[i : i + k] = True

    weights[is_outlier] = WEEKLY_OUTLIER_WEIGHT
    weights[is_extreme] = WEEKLY_EXTREME_WEIGHT

    return weights, is_outlier, is_extreme


def run_mc(pair: str, day_str: str):
    lookback = TF_CFG["lookback"]
    forecast = TF_CFG["forecast"]
    periods_year = TF_CFG["periods_year"]

    df = fetch_data(pair)
    if len(df) < lookback:
        return None, False

    closes = df["Close"].values[-lookback:]
    current = float(closes[-1].item())

    if current <= 0:
        return None, False

    log_returns = np.log(closes[1:] / closes[:-1])
    if len(log_returns) < 2:
        return None, False

    # ── 漂移 · 方案 B：算术漂移 + GBM 半方差修正 ──────────────────────
    # 历史对数收益均值 m = mean(log_returns) 是「对数漂移」(μ − σ²/2)，
    # 不能直接当作算术漂移 μ 使用（否则模拟路径会多出 −σ²/2 的系统性下偏）。
    # 先换算为算术漂移 μ_step = m + σ²/2，再由 GBM 关系
    # step_log_drift = μ_step − σ²/2 得回 m，
    # 从而保证每步模拟对数收益均值 == 历史样本对数收益均值。
    log_ret_mean = float(np.mean(log_returns))
    log_ret_var = float(np.var(log_returns))  # 总体方差 (ddof=0) = 每步 σ²

    # ── 周线异常周降权（仅 W 侧）：只降权、不删除，保留完整时间序列 ──────────
    # 权重默认 1.0；weekly_outlier_detect=False 时权重恒 1.0，
    # 加权 mean/var 与 np.mean/np.var 逐位相等 → 行为与旧版完全一致。
    weekly_quality = None
    if TF == "W":
        weights, is_outlier, is_extreme = weekly_outlier_weights(log_returns)
        w_sum = float(np.sum(weights))
        log_ret_mean = float(np.sum(weights * log_returns) / w_sum)
        log_ret_var = float(np.sum(weights * (log_returns - log_ret_mean) ** 2) / w_sum)
        weekly_quality = {
            "detect_enabled": bool(WEEKLY_OUTLIER_DETECT),
            "z_threshold": WEEKLY_Z_THRESHOLD,
            "outlier_weight": WEEKLY_OUTLIER_WEIGHT,
            "extreme_weight": WEEKLY_EXTREME_WEIGHT,
            "sample_total": int(lookback),
            "sample_eff": round(w_sum, 2),
            "outlier_weeks": int(np.count_nonzero(is_outlier)),
            "extreme_weeks": int(np.count_nonzero(is_extreme)),
        }

    drift = (log_ret_mean + 0.5 * log_ret_var) * periods_year  # 年化算术漂移 μ
    vol = float(np.sqrt(log_ret_var) * np.sqrt(periods_year))
    dt = 1 / periods_year

    seed_str = f"{pair}_{day_str}"
    seed_val = int(hashlib.md5(seed_str.encode()).hexdigest(), 16) % (2**32)
    rng = np.random.default_rng(seed_val)
    scale_factor = (
        np.sqrt((STUDENT_T_DF - 2) / STUDENT_T_DF)
        if STUDENT_T_DF > 2
        else 1.0
    )

    t_shocks = (
        rng.standard_t(STUDENT_T_DF, size=(SIMULATIONS, forecast))
        * scale_factor
    )

    # 半方差修正项：step_drift == log_ret_mean（见上方方案 B 推导）
    step_drift = (drift / periods_year) - 0.5 * (vol**2) / periods_year
    step_diffusion = vol * np.sqrt(dt) * t_shocks
    log_returns_matrix = step_drift + step_diffusion

    paths = np.empty((SIMULATIONS, forecast + 1))
    paths[:, 0] = current
    paths[:, 1:] = current * np.exp(np.cumsum(log_returns_matrix, axis=1))

    final = paths[:, -1]
    lower = float(np.percentile(final, (1 - CONFIDENCE) / 2 * 100))
    upper = float(np.percentile(final, (1 + CONFIDENCE) / 2 * 100))

    pct_changes = (final - current) / current
    var_95 = float(np.percentile(pct_changes, 5))
    tail = pct_changes[pct_changes <= var_95]
    cvar_95 = float(np.mean(tail)) if len(tail) else var_95

    percentile = round((np.sum(final <= current) / SIMULATIONS) * 100, 1)
    p_up = round((np.sum(final > current) / SIMULATIONS) * 100, 1)
    p_down = round(100 - p_up, 1)

    touch_upper = round(
        (np.any(paths >= upper, axis=1).sum() / SIMULATIONS) * 100, 1
    )
    touch_lower = round(
        (np.any(paths <= lower, axis=1).sum() / SIMULATIONS) * 100, 1
    )

    if percentile >= 85 and p_down > 55:
        regime = f"🔴 {TF} OVERBOUGHT | Mean-Reversion Risk"
    elif percentile <= 15 and p_up > 55:
        regime = f"🟢 {TF} OVERSOLD | Bullish Reversal Chance"
    elif abs(drift) > vol * 0.7 and max(p_up, p_down) > 60:
        regime = f"⚡ {TF} STRONG MOMENTUM"
    elif abs(p_up - p_down) < 4 and abs(drift) < vol * 0.3:
        regime = f"⏳ {TF} CONSOLIDATION RANGE"
    else:
        regime = f"🔹 {TF} NEUTRAL"

    dec = 3 if "JPY" in pair else 5

    # 区间宽度合理性标注：只预警、不静默截断（仅 W 侧）
    if weekly_quality is not None:
        half_side_pct = max(upper - current, current - lower) / current * 100.0
        if half_side_pct > W_RANGE_SIDE_WARN_PCT:
            logger.warning(
                "⚠️ WARN: W_RANGE_UNUSUALLY_WIDE pair=%s width=%.1f%%",
                pair,
                half_side_pct,
            )
        if vol * 100.0 > W_ANN_VOL_WARN_PCT:
            logger.warning(
                "⚠️ WARN: W_VOL_HIGH pair=%s ann_vol=%.1f%%",
                pair,
                vol * 100.0,
            )

    distribution = build_distribution(
        final,
        simulations=SIMULATIONS,
        forecast=forecast,
        student_t_df=STUDENT_T_DF,
        decimals=dec,
    )

    result = {
        "timeframe": TF,
        "pair": pair,
        "current_price": round(current, dec),
        "ann_drift_pct": round(drift * 100, 2),
        "ann_vol_pct": round(vol * 100, 2),
        "range_90": [round(lower, dec), round(upper, dec)],
        "percentile_rank": percentile,
        "p_up": p_up,
        "p_down": p_down,
        "p_up_pct": p_up,
        "p_down_pct": p_down,
        "touch_upper_pct": touch_upper,
        "touch_lower_pct": touch_lower,
        "var_95": round(var_95, 4),
        "cvar_95": round(cvar_95, 4),
        # expected_price：MC 终值的**有限样本经验均值**，非理论期望。
        # Student-t 厚尾（df=5）下 E[e^X] 理论不存在，样本均值随重抽样不稳定，
        # 不得作为可靠理论期望使用；稳健位置量请取 distribution.quantiles["0.50"]（中位数）。
        "expected_price": round(float(np.mean(final)), dec),
        "regime": regime,
        "distribution": distribution,
        "lookback": lookback,
        "forecast": forecast,
        "simulations": SIMULATIONS,
        "generated_utc": datetime.now(timezone.utc).isoformat(),
    }
    # 仅 W 侧携带异常周降权元数据；D/M 记录保持不变
    if weekly_quality is not None:
        result["weekly_quality"] = weekly_quality
    return result, True


# ==========================================
# 💾 UNIFIED ATOMIC SAVE
# ==========================================

def save_batch_mc_safely(
    data_payload: dict,
    target_file: Path,
    glob_pattern: str,
    max_files: int = MAX_HISTORY_FILES,
) -> None:
    target_file.parent.mkdir(parents=True, exist_ok=True)
    temp_file = target_file.with_suffix(f".tmp{os.getpid()}")

    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(data_payload, f, indent=2, ensure_ascii=False)

    temp_file.replace(target_file)

    history_files = sorted(
        target_file.parent.glob(glob_pattern),
        key=os.path.getmtime,
    )

    if len(history_files) > max_files:
        for old_file in history_files[:-max_files]:
            try:
                old_file.unlink()
            except OSError:
                pass


def send_telegram_notification(results: list[dict], generated_at: str) -> bool:
    """Best-effort notification; delivery failures never fail the MC run."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "").strip()
    if not token or not chat_id:
        logger.info(
            "Telegram notification skipped: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID/CHAT_ID must be configured."
        )
        return False

    lines = [f"{TF_CFG['report_title']} — {generated_at} UTC", f"Pairs processed: {len(results)}"]
    for item in results:
        lines.append(
            f"{item['pair']}: {item['current_price']} | {item['regime']} | "
            f"P(up) {item['p_up']}% / P(down) {item['p_down']}%"
        )
    message = "\n".join(lines)
    if len(message) > 4096:
        message = message[:4075] + "\n… (truncated)"

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = urllib.parse.urlencode({"chat_id": chat_id, "text": message}).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
        if not result.get("ok"):
            logger.error("Telegram rejected notification: %s", result.get("description", "unknown API error"))
            return False
        logger.info("Telegram notification delivered.")
        return True
    except urllib.error.HTTPError as exc:
        # Do not log the request URL: it contains the bot token.
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            detail = str(exc)
        logger.error("Telegram HTTP error %s: %s", exc.code, detail)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        logger.error("Telegram notification failed (%s): %s", type(exc).__name__, exc)
    except Exception:
        logger.exception("Unexpected Telegram notification error")
    return False


# ==========================================
# 🚀 MAIN RUN
# ==========================================

def main():
    now_dt = datetime.now(timezone.utc)
    now_str = now_dt.strftime("%Y%m%d_%H%M")

    all_results = []
    pairs_results_map = {}
    current_prices = {}

    print(f"🔬 {TF_CFG['report_title']} — {now_str} UTC | Pairs: {len(PAIRS)}")

    for pair in PAIRS:
        print(f"🔄 Processing: {pair} [{TF}]")
        data, ok = run_mc(pair, now_dt.strftime("%Y%m%d"))

        if not ok:
            print(f"⚠️ Skipped {pair} [{TF}]")
            continue

        all_results.append(data)
        pairs_results_map[pair] = data
        current_prices[pair] = data["current_price"]

        if log_mc_observation:
            log_mc_observation(data)

    if not all_results:
        print("⚠️ No valid pair results generated.")
        return

    batch_payload = {
        "metadata": {
            "timeframe": TF,
            "generated_utc": now_dt.isoformat(),
            "total_pairs": len(all_results),
            "simulations": SIMULATIONS,
            "lookback": TF_CFG["lookback"],
            "forecast": TF_CFG["forecast"],
        },
        "results": pairs_results_map,
    }
    batch_payload = segment_mc_data(batch_payload, date=now_dt.strftime("%Y%m%d"))
    batch_payload = segment_prob_data(batch_payload)

    unified_filename = f"mc_{TF}_all_pairs_{now_str}.json"
    save_batch_mc_safely(
        batch_payload,
        RESULTS_DIR / unified_filename,
        glob_pattern=f"mc_{TF}_all_pairs_*.json",
    )
    print(f"✅ Saved unified batch → {RESULTS_DIR / unified_filename}")

    if write_audit_report:
        try:
            md_path, json_path = write_audit_report(batch_payload, RESULTS_DIR, now_str)
            print(f"🧾 Audit written → {md_path}")
        except Exception:
            logger.exception("Daily MC audit report failed (non-fatal)")

    if resolve_pending_mc_observations:
        if resolved := resolve_pending_mc_observations(current_prices):
            print(f"📊 Resolved {resolved} pending MC observation(s)")

    send_telegram_notification(all_results, now_str)

    print(f"✅ Run complete — {len(all_results)} pairs processed.")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logger.exception("%s Monte Carlo run failed", TF)
        sys.exit(1)
