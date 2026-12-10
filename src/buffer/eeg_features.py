"""
Réplica del cálculo de features por época de 10 s usado en el pipeline
offline del equipo Fondef (archivo original:
`__EEG_01_preproc_v3_batch_automaticAR_v2.py`), para poder usarlo en
tiempo real.

Los umbrales, las bandas, el orden de operaciones y hasta los nombres de
las features son los mismos que en el script original.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import numpy as np
import mne
import ordpy

import funcsLZ
from funcsLZ import get_LZc

# ---------------------------------------------------------------------------
# Copiado tal cual del script original
# ---------------------------------------------------------------------------
EEG_FEATURES_LABELS: List[str] = [
    "total_power_db",
    "delta_power_db_abs",
    "theta_power_db_abs",
    "alpha_power_db_abs",
    "beta_power_db_abs",
    "delta_power_rel",
    "theta_power_rel",
    "alpha_power_rel",
    "beta_power_rel",
    "SEF_95",
    "SEF_90",
    "SEF_50",
    "LZc",
    "PermEntropy",
    "BurstSuppression_%",
]

BANDS: Dict[str, list] = {"Delta": [0, 4], "Theta": [4, 7], "Alpha": [7, 13], "Beta": [15, 30]}

# Mismos 3 tipos de artefacto que n_artifacts[..., 0/1/2] en el script original
ARTIFACT_TYPES: List[str] = ["peak_diff_gt_50uV", "flat_run_gt_300ms", "mean_abs_amp_gt_40uV"]

EPOCH_SEC = 10.0  # largo de época fijado por el script original


# ---------------------------------------------------------------------------
def check_artifact_v3(epoch_data_raw: np.ndarray, fs: float) -> Tuple[bool, Optional[int]]:
    """Replica de las 3 reglas de rechazo de artefactos del script
    original, evaluadas en el mismo orden (peak_diff -> flat run -> avg
    amplitude), sobre la época sin remover DC todavía.

    Devuelve (rechazada?, índice de ARTIFACT_TYPES o None).
    """
    epoch_diff = np.diff(epoch_data_raw)

    peak_diff = np.max(np.abs(epoch_diff))

    i = 0
    max_n_flat_abs = 0
    max_n_flat_temp = 0
    while i < len(epoch_diff - 1):
        if epoch_diff[i] == 0.0:
            max_n_flat_temp += 1
        elif epoch_diff[i] > 0:
            if max_n_flat_temp > max_n_flat_abs:
                max_n_flat_abs = max_n_flat_temp
            max_n_flat_temp = 0
        i += 1
    if max_n_flat_temp > max_n_flat_abs:
        max_n_flat_abs = max_n_flat_temp

    epoch_data = epoch_data_raw - np.mean(epoch_data_raw)  # remove DC (igual que el original)
    avg_abs_amp = np.mean(np.abs(epoch_data))

    max_n_flat_threshold = round(0.3 * fs)  # 300 ms a la fs real de la época (en el codigo original era un numero de epocas fijo)

    if peak_diff > 50:
        return True, 0
    if max_n_flat_abs > max_n_flat_threshold:
        return True, 1
    if avg_abs_amp > 40:
        return True, 2
    return False, None


def compute_epoch_features_v3(
    epoch_data_raw: np.ndarray, fs: float
) -> Tuple[Optional[Dict[str, float]], Optional[int]]:
    """Replica del bloque de cálculo de features de una época de
    10 s (líneas ~303-366 del script original). `epoch_data_raw` es 1
    canal, sin remover DC. Devuelve (features, artifact_idx): features es un dict
    con las 15 features de `EEG_FEATURES_LABELS`, o None si la época fue
    rechazada por artefacto; artifact_idx es el índice en ARTIFACT_TYPES
    de la regla que rechazó la época, o None si no fue rechazada.
    """
    rejected, artifact_idx = check_artifact_v3(epoch_data_raw, fs)
    if rejected:
        return None, artifact_idx

    epoch_data = epoch_data_raw - np.mean(epoch_data_raw)  # remove DC

    psd, freqs = mne.time_frequency.psd_array_multitaper(
        epoch_data, sfreq=fs, fmin=0.5, fmax=40, normalization="full",
        remove_dc=True, output="power", n_jobs=3, verbose=False,
    )

    out: Dict[str, float] = {}

    total_power = np.nansum(psd)
    out["total_power_db"] = 10 * np.log10(total_power)

    for band_label, (lo, hi) in BANDS.items():
        lo_idx = np.argmin(np.abs(freqs - lo))
        hi_idx = np.argmin(np.abs(freqs - hi))
        band_power = np.nanmedian(psd[lo_idx:hi_idx])
        key_prefix = band_label.lower()
        out[f"{key_prefix}_power_db_abs"] = 10 * np.log10(band_power)
        out[f"{key_prefix}_power_rel"] = band_power / total_power

    out["LZc"] = get_LZc(epoch_data)
    out["PermEntropy"] = ordpy.permutation_entropy(epoch_data, dx=3, taux=1)

    if np.any(np.isnan(psd)):
        # el script original hace 'continue' acá y deja SEF sin calcular
        # (quedan NaN en el arreglo preasignado). Replicamos ese resultado.
        out["SEF_95"] = np.nan
        out["SEF_90"] = np.nan
        out["SEF_50"] = np.nan
    else:
        cumsum_psd = np.cumsum(psd)
        for pct, key in [(0.95, "SEF_95"), (0.90, "SEF_90"), (0.50, "SEF_50")]:
            target = total_power * pct
            idx = np.argmin(np.abs(cumsum_psd - target))
            out[key] = freqs[idx]

    n_pts_per_epoch = epoch_data.shape[0]
    iso_idxs = np.abs(epoch_data) < 10  # +/-10 uV, igual que el original
    n_consec = 0
    periods = []
    for iso in iso_idxs:
        if iso:
            n_consec += 1
        if (n_consec > 0) and (not iso):
            periods.append(n_consec)
            n_consec = 0
    if (n_consec > 0) and iso_idxs[-1]:
        periods.append(n_consec)
    bs_periods = [p for p in periods if p > fs]
    n_pts_in_bs = int(np.sum(bs_periods)) if bs_periods else 0
    out["BurstSuppression_%"] = 100 * (n_pts_in_bs / n_pts_per_epoch)

    assert set(out.keys()) == set(EEG_FEATURES_LABELS), (
        f"Las features calculadas no calzan con EEG_FEATURES_LABELS: "
        f"{set(out.keys()) ^ set(EEG_FEATURES_LABELS)}"
    )
    return out, None
