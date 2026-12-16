#!/usr/bin/env python3
"""
Pure-Python Online Ridge Lojistik Regresyon Skorlayıcı (v4 ML)
-------------------------------------------------------------
- Harici kütüphane gerektirmez (numpy/sklearn yok; GitHub Actions uyumlu).
- Başlangıç ağırlıkları 44 günlük (2026-11-01 -> 2026-12-14, 184 adet 1m-doğrulanmış
  Kanal B işlemi) sızıntısız Walk-Forward kalibrasyonundan gelir.
- Canlı simülasyonda `ml_features` taşıyan kapanmış işlemler (`TP`/`SL`) biriktikçe
  45 günlük üstel zaman-zayıflaması + 44 günlük prior'a dayalı MAP Ridge L2 regülarizasyonu ile
  kendi kendini yeniden eğitir ve değişen piyasa rejimine adapte olur.
"""
import math
import time

FEAT_NAMES = [
    "log_vol_24h",
    "rise_pct",
    "rsi14",
    "pos_24h",
    "sl_pct",
    "is_ayi",
    "wick_pct",
    "log_vol_med_x",
]

FEAT_LABELS_TR = {
    "log_vol_24h": "24s Hacim",
    "rise_pct": "15dk Yükseliş",
    "rsi14": "RSI(14)",
    "pos_24h": "24s Konum",
    "sl_pct": "Stop Mesafe",
    "is_ayi": "AYI Rejimi",
    "wick_pct": "Üst Fitil",
    "log_vol_med_x": "Medyan Hacim(x)",
}

# 44 günlük OKX 1m backtest kalibrasyonu (N=184 kapalı Kanal B işlemi)
PRIOR_MEANS = [13.1602, 7.4003, 63.9009, 0.5071, 2.8989, 0.7935, 15.7348, 2.8264]
PRIOR_STD = [1.4955, 2.9803, 19.4167, 0.2782, 0.4853, 0.4048, 17.3715, 1.4102]
PRIOR_W = [0.2594, -0.2603, -0.2319, 0.1992, -0.2026, -0.1663, -0.0809, 0.0707]
PRIOR_B = -1.2881


def _sigmoid(z):
    if z > 35.0:
        return 1.0
    if z < -35.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-z))


def calc_rsi(closes, period=14):
    """15 dakikalık kapanış serisinden Wilder/SMA tabanlı RSI(14) hesaplar."""
    if not closes or len(closes) < period + 1:
        return 50.0
    gains = 0.0
    losses = 0.0
    for i in range(-period, 0):
        diff = closes[i] - closes[i - 1]
        if diff > 0:
            gains += diff
        else:
            losses -= diff
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    rs = (gains / period) / (losses / period)
    return round(100.0 - 100.0 / (1.0 + rs), 2)


def build_features(vol24h, rise_pct, rsi14, pos_24h, sl_pct, is_ayi, wick_pct, vol_med_x):
    """Öznitelik sözlüğü ve sıralı vektör üretir."""
    vec = [
        round(math.log1p(max(0.0, float(vol24h or 0.0))), 4),
        round(float(rise_pct or 0.0), 3),
        round(float(rsi14 if rsi14 is not None else 50.0), 2),
        round(min(max(float(pos_24h if pos_24h is not None else 0.5), -0.1), 1.5), 4),
        round(float(sl_pct or 2.5), 3),
        1.0 if is_ayi else 0.0,
        round(float(wick_pct or 0.0), 2),
        round(math.log1p(max(0.0, float(vol_med_x or 1.0))), 4),
    ]
    return dict(zip(FEAT_NAMES, vec))


def _to_vec(feat_dict):
    return [float(feat_dict.get(k, m)) for k, m in zip(FEAT_NAMES, PRIOR_MEANS)]


def load_or_train_model(trades, min_live=50, half_life_days=45.0, prior_anchor=24.0, now_ms=None):
    """
    Canlı kapanmış `TP`/`SL` işlemlerinden (`ml_features` içeren) çevrimiçi MAP Ridge Lojistik
    Regresyon modeli eğitir. Canlı veri < min_live ise 44 günlük kalibre prior ile başlar.
    """
    now_ms = int(now_ms or time.time() * 1000)
    samples = []
    for t in trades or []:
        if t.get("channel", "B") not in ("B", "A"):
            continue
        if t.get("status") not in ("TP", "SL"):
            continue
        feats = t.get("ml_features")
        if not isinstance(feats, dict) or not feats:
            continue
        ts = int(t.get("closed_ts") or t.get("opened_ts") or now_ms)
        age_days = max(0.0, (now_ms - ts) / 86400_000.0)
        sample_w = math.exp(-math.log(2.0) * age_days / max(1.0, half_life_days))
        samples.append((_to_vec(feats), 1.0 if t["status"] == "TP" else 0.0, sample_w))

    n_live = len(samples)
    if n_live < min_live:
        return {
            "mode": "prior_44d" if n_live == 0 else "prior_warming",
            "n_live": n_live,
            "min_live": min_live,
            "means": list(PRIOR_MEANS),
            "stds": list(PRIOR_STD),
            "w": list(PRIOR_W),
            "b": PRIOR_B,
        }

    # Yeterli canlı örnek varsa öznitelik ölçeklerini prior ile harmanla (kayma koruması)
    d = len(FEAT_NAMES)
    w_sum = sum(sw for _, _, sw in samples)
    live_blend = min(1.0, n_live / 60.0)

    means = []
    stds = []
    for j in range(d):
        m_live = sum(vec[j] * sw for vec, _, sw in samples) / max(w_sum, 1e-9)
        var_live = sum(((vec[j] - m_live) ** 2) * sw for vec, _, sw in samples) / max(w_sum, 1e-9)
        s_live = max(1e-4, math.sqrt(var_live))
        means.append(live_blend * m_live + (1.0 - live_blend) * PRIOR_MEANS[j])
        stds.append(live_blend * s_live + (1.0 - live_blend) * PRIOR_STD[j])

    Xs = [[(vec[j] - means[j]) / stds[j] for j in range(d)] for vec, _, _ in samples]

    # Warm-start from PRIOR_W, MAP Ridge penalty pulling smoothly toward PRIOR_W when n_live is moderate
    w = list(PRIOR_W)
    b = PRIOR_B
    anchor = prior_anchor * max(0.25, 1.0 - min(0.75, n_live / 160.0))
    lr = 0.08
    for _ in range(200):
        gw = [0.0] * d
        gb = 0.0
        for (vec, y, sw), xs in zip(samples, Xs):
            p = _sigmoid(b + sum(w[j] * xs[j] for j in range(d)))
            err = (p - y) * sw
            gb += err
            for j in range(d):
                gw[j] += err * xs[j]
        b -= lr * (gb / max(w_sum, 1e-9) + (anchor * 0.25 / max(w_sum, 1.0)) * (b - PRIOR_B))
        for j in range(d):
            w[j] -= lr * (gw[j] / max(w_sum, 1e-9) + (anchor / max(w_sum, 1.0)) * (w[j] - PRIOR_W[j]))

    return {
        "mode": "online_adaptive",
        "n_live": n_live,
        "min_live": min_live,
        "means": [round(v, 5) for v in means],
        "stds": [round(v, 5) for v in stds],
        "w": [round(v, 5) for v in w],
        "b": round(b, 5),
    }


def score_signal(model, feat_dict):
    """P(Win) tahmini [0..1] ve en etkili 3 pozitif/negatif katkıyı döner."""
    vec = _to_vec(feat_dict)
    means, stds, w, b = model["means"], model["stds"], model["w"], model["b"]
    contribs = []
    z = b
    for j, name in enumerate(FEAT_NAMES):
        c = w[j] * ((vec[j] - means[j]) / max(stds[j], 1e-6))
        z += c
        contribs.append((name, c))
    prob = round(_sigmoid(z), 4)
    contribs.sort(key=lambda x: -abs(x[1]))
    top_drivers = [
        f"{FEAT_LABELS_TR[n]}({val:+.2f})" for n, val in contribs[:3]
    ]
    return prob, top_drivers


def model_summary(model):
    """Rapor ve dashboard için okunaklı özet döner."""
    weights = [
        {"feature": name, "label": FEAT_LABELS_TR[name], "weight": round(w, 4)}
        for name, w in sorted(zip(FEAT_NAMES, model["w"]), key=lambda x: -abs(x[1]))
    ]
    return {
        "mode": model["mode"],
        "n_live": model["n_live"],
        "min_live": model["min_live"],
        "intercept": round(model["b"], 4),
        "weights": weights,
    }

