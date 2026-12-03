# fitting_engine.py
"""
Consolidated fitting module
Contains peak detection, model definitions, and fitting orchestration
"""

import multiprocessing as mp
import os
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import lru_cache

import config
import numpy as np
from lmfit import Parameters
from lmfit.lineshapes import skewed_gaussian, skewed_voigt
from lmfit.models import (
    GaussianModel,
    LinearModel,
    LorentzianModel,
    PolynomialModel,
    SkewedGaussianModel,
    SkewedVoigtModel,
    VoigtModel,
)
from scipy.optimize import minimize_scalar
from scipy.signal import find_peaks, peak_widths
from scipy.special import wofz
from utils import debug_print

SKEWED_PEAK_TYPES = ("Skewed Gaussian", "Skewed Voigt")

# =============================================================================
# PEAK HEIGHT <-> AREA
# =============================================================================
# lmfit's peak models are parameterised by `amplitude`, which is the peak area. The
# GUI's Height field is the peak height (its maximum), so each peak gets a free
# `p{i}_height` parameter, and amplitude is tied to it by the constraint
# amplitude = height / unit_height(...), where unit_height is the maximum of the same
# shape with area 1. "Fix height" and the height bounds then act on the real height.


def _tiny(value):
    return max(value, 1e-15)


def unit_height_gaussian(sigma):
    return 1.0 / (_tiny(sigma) * np.sqrt(2 * np.pi))


def unit_height_lorentzian(sigma):
    return 1.0 / (np.pi * _tiny(sigma))


def unit_height_voigt(sigma, gamma):
    # lmfit's own Voigt height expression, for amplitude 1
    return float(np.real(wofz(1j * gamma / (_tiny(sigma) * np.sqrt(2))))) / (
        _tiny(sigma) * np.sqrt(2 * np.pi)
    )


def _shape_maximum(shape, width):
    """(position, value) of the maximum of a single-peaked shape centred near 0: a
    coarse grid finds the neighbourhood, a bounded scalar search refines it."""
    x = np.linspace(-10 * width, 10 * width, 401)
    y = shape(x)
    i = int(np.argmax(y))
    lo, hi = x[max(i - 1, 0)], x[min(i + 1, x.size - 1)]
    found = minimize_scalar(
        lambda t: -shape(np.array([t]))[0],
        bounds=(lo, hi),
        method="bounded",
        options={"xatol": 1e-9 * width},
    )
    return float(found.x), float(-found.fun)


# The unit heights below run a grid search plus a scalar minimisation, and lmfit re-evaluates
# the height constraint on every residual call, mostly with parameters it has already seen
# (a step in another parameter). An exact-value cache answers those without touching the
# numbers: rounding the arguments would flatten the finite-difference steps lmfit takes.
@lru_cache(maxsize=8192)
def _unit_height_skewed_gaussian(sigma, gamma):
    # gamma is the skewness here; there is no closed form for the maximum
    return _shape_maximum(lambda x: skewed_gaussian(x, 1.0, 0.0, sigma, gamma), _tiny(sigma))[1]


@lru_cache(maxsize=8192)
def _unit_height_skewed_voigt(sigma, gamma, skew):
    return _shape_maximum(
        lambda x: skewed_voigt(x, 1.0, 0.0, sigma, gamma, skew), _tiny(sigma) + gamma
    )[1]


def unit_height_skewed_gaussian(sigma, gamma):
    return _unit_height_skewed_gaussian(float(sigma), float(gamma))


def unit_height_skewed_voigt(sigma, gamma, skew):
    return _unit_height_skewed_voigt(float(sigma), float(gamma), float(skew))


# Peak type -> (unit-height function, the parameters it takes, in order)
UNIT_HEIGHT = {
    "Gaussian": (unit_height_gaussian, ("sigma",)),
    "Lorentzian": (unit_height_lorentzian, ("sigma",)),
    "Voigt": (unit_height_voigt, ("sigma", "gamma")),
    "Skewed Gaussian": (unit_height_skewed_gaussian, ("sigma", "gamma")),
    "Skewed Voigt": (unit_height_skewed_voigt, ("sigma", "gamma", "skew")),
}


def skewed_peak_shape(peak_type, values, n_points=20001):
    """Actual maximum position, height and FWHM of a fitted skewed peak.

    For the skewed lmfit models `center` is a location parameter, not the
    position of the maximum, and lmfit provides no height or FWHM for them.
    The shape is evaluated on a fine grid around `center` instead.

    Parameters:
    -----------
    peak_type : str
        "Skewed Gaussian" or "Skewed Voigt"
    values : dict
        Fitted parameter values without the peak prefix
        (amplitude, center, sigma, gamma and, for Skewed Voigt, skew)

    Returns:
    --------
    dict: position, height, fwhm (fwhm is NaN if a half-maximum crossing
    falls outside the grid)
    """
    amp, cen, sig, gam = (values[k] for k in ("amplitude", "center", "sigma", "gamma"))
    if peak_type == "Skewed Gaussian":
        # gamma is the skewness here; the peak spreads over a few sigma
        half_range = 10 * sig
        x = np.linspace(cen - half_range, cen + half_range, n_points)
        y = skewed_gaussian(x, amp, cen, sig, gam)
    else:
        # gamma is the Lorentzian half width, whose tails reach further out
        half_range = 10 * (sig + gam)
        x = np.linspace(cen - half_range, cen + half_range, n_points)
        y = skewed_voigt(x, amp, cen, sig, gam, values["skew"])

    i_max = int(np.argmax(y))
    height = float(y[i_max])
    half = height / 2

    below_left = np.nonzero(y[:i_max] < half)[0]
    below_right = np.nonzero(y[i_max:] < half)[0]
    if height <= 0 or below_left.size == 0 or below_right.size == 0:
        fwhm = np.nan
    else:
        # Linear interpolation of the half-maximum crossing on each side
        lo = below_left[-1]
        x_left = np.interp(half, [y[lo], y[lo + 1]], [x[lo], x[lo + 1]])
        hi = i_max + below_right[0]
        x_right = np.interp(half, [y[hi], y[hi - 1]], [x[hi], x[hi - 1]])
        fwhm = float(x_right - x_left)

    return {"position": float(x[i_max]), "height": height, "fwhm": fwhm}


# =============================================================================
# PEAK DETECTION
# =============================================================================


def available_cpus(cap=8):
    """CPUs this process may use, at most `cap`. mp.cpu_count() reports the host's cores, which
    in a container is often 32 to 128: one worker process per host core exhausts the memory."""
    counter = getattr(os, "process_cpu_count", None)
    if counter is not None:
        count = counter()
    elif hasattr(os, "sched_getaffinity"):
        count = len(os.sched_getaffinity(0))
    else:
        count = mp.cpu_count()
    return max(1, min(count or 1, cap))


class PeakDetector:
    """Class to handle automatic peak detection in photoluminescence spectra"""

    def __init__(self):
        self.default_params = {
            "height": None,
            "threshold": None,
            "distance": 5,
            "prominence": None,
            "width": None,
            "wlen": None,
            "rel_height": 0.5,
            "plateau_size": None,
        }

    def detect_peaks(self, wavelengths, intensities, **kwargs):
        """
        Detect peaks in a spectrum

        Parameters:
        -----------
        wavelengths : array
            Wavelength values
        intensities : array
            Intensity values
        **kwargs : dict
            Peak detection parameters

        Returns:
        --------
        list: List of detected peak information
        """
        # Merge default parameters with user input
        params = {**self.default_params, **kwargs}

        # Detect on finite points only. Indices below refer to these compacted
        # arrays, so centers stay correct; `distance` counts samples and can span
        # across a removed hole.
        finite_mask = np.isfinite(intensities)
        wavelengths = np.asarray(wavelengths)[finite_mask]
        intensities = np.asarray(intensities)[finite_mask]
        if len(intensities) == 0:
            debug_print("Peak detection skipped: no finite data points", "FITTING")
            return []

        # Find peaks
        peaks, properties = find_peaks(intensities, **params)

        # Calculate additional peak properties
        peak_info = []

        for i, peak_idx in enumerate(peaks):
            # Basic peak information
            peak_data = {
                "index": peak_idx,
                "center": wavelengths[peak_idx],
                "height": intensities[peak_idx],
                "prominence": properties.get("prominences", [None])[i]
                if "prominences" in properties
                else None,
            }

            # Calculate peak width
            try:
                widths, width_heights, left_ips, right_ips = peak_widths(
                    intensities, [peak_idx], rel_height=params["rel_height"]
                )
                peak_data["width"] = widths[0]
                peak_data["width_height"] = width_heights[0]
                peak_data["left_base"] = (
                    wavelengths[int(left_ips[0])]
                    if left_ips[0] < len(wavelengths)
                    else wavelengths[0]
                )
                peak_data["right_base"] = (
                    wavelengths[int(right_ips[0])]
                    if right_ips[0] < len(wavelengths)
                    else wavelengths[-1]
                )

                # Estimate sigma for Gaussian approximation
                # FWHM = 2.355 * sigma for Gaussian
                peak_data["sigma"] = (peak_data["right_base"] - peak_data["left_base"]) / 2.355

            except Exception as e:
                debug_print(f"Peak width estimate failed ({e}); default width used", "FIT")
                peak_data["width"] = 10.0
                peak_data["sigma"] = 5.0
                peak_data["width_height"] = peak_data["height"] / 2

            # Calculate peak area (rough approximation)
            try:
                left_idx = max(0, peak_idx - int(peak_data["width"]))
                right_idx = min(len(intensities), peak_idx + int(peak_data["width"]))
                peak_data["area"] = np.trapezoid(
                    intensities[left_idx:right_idx], wavelengths[left_idx:right_idx]
                )
            except Exception as e:
                debug_print(f"Peak area integration failed ({e}); Gaussian estimate used", "FIT")
                peak_data["area"] = peak_data["height"] * peak_data["sigma"] * np.sqrt(2 * np.pi)

            peak_info.append(peak_data)

        return peak_info


# =============================================================================
# FITTING MODELS
# =============================================================================


class FittingModels:
    """Class to handle fitting of photoluminescence spectra"""

    def __init__(self):
        self.available_peak_models = {
            "Gaussian": GaussianModel,
            "Voigt": VoigtModel,
            "Lorentzian": LorentzianModel,
            "Linear": LinearModel,
            "Polynomial": PolynomialModel,
            "Skewed Gaussian": SkewedGaussianModel,
            "Skewed Voigt": SkewedVoigtModel,
        }

        # The GUI fits peaks on data whose background was removed beforehand, so it always
        # passes "None". An exponential background was dropped: lmfit starts it at decay=1,
        # which underflows for x in nm, so it never moved from its start values.
        self.available_background_models = {
            "Linear": LinearModel,
            "Polynomial": PolynomialModel,
        }

    def create_composite_model(self, fit_params):
        """
        Create a composite model based on the fitting parameters

        Parameters:
        -----------
        fit_params : dict
            Dictionary containing model parameters

        Returns:
        --------
        CompositeModel: The composite model for fitting
        Parameters: Initial parameter values
        """
        model = None
        params = Parameters()
        center_bound = fit_params.get("center_bound", config.DEFAULT_CENTER_BOUND)

        # Add background model
        if fit_params["background_model"] != "None":
            if fit_params["background_model"] == "Polynomial":
                bg_model = PolynomialModel(degree=fit_params["poly_degree"], prefix="bg_")
            elif fit_params["background_model"] == "Linear":
                bg_model = LinearModel(prefix="bg_")
            else:
                raise ValueError(
                    f"Unknown background model {fit_params['background_model']!r}; "
                    f"use one of {['None', *self.available_background_models]}"
                )

            model = bg_model
            params.update(bg_model.make_params())

        # Add peak models
        # Add peak models
        for i, peak_info in enumerate(fit_params["peak_models"]):
            peak_type = peak_info["type"]

            # Special handling for Polynomial which needs degree parameter
            if peak_type == "Polynomial":
                degree = peak_info.get("poly_degree", 2)
                peak_model = PolynomialModel(degree=degree, prefix=f"p{i}_")
            else:
                peak_model_class = self.available_peak_models[peak_type]
                peak_model = peak_model_class(prefix=f"p{i}_")

            if model is None:
                model = peak_model
            else:
                model = model + peak_model

            # Set initial parameters
            peak_params = peak_model.make_params()

            # Set initial values based on UI input (the height: see _set_height)

            def _bounds(key_min, key_max, default_min, default_max, floor=1e-9):
                """Resolve (min, max) honoring user-provided bounds. If only one
                side is provided and the auto-default for the other side would
                invalidate it (e.g. auto min > user max), relax the auto side
                down to `floor` / up to +inf so the user's bound is preserved."""
                umin = peak_info.get(key_min)  # noqa: B023 - called within this loop pass
                umax = peak_info.get(key_max)  # noqa: B023 - called within this loop pass
                lo = umin if umin is not None else default_min
                hi = umax if umax is not None else default_max
                if umax is not None and umin is None and lo >= hi:
                    lo = floor
                if umin is not None and umax is None and hi <= lo:
                    hi = float("inf")
                return lo, hi

            def _gamma_start(value, lo, hi):
                """Keep a free Voigt gamma off its lower bound. lmfit's bound
                transform is flat at the bound, so a start value there (a typed or
                default 0 is clipped to it, and "Update from Fit" writes it back
                for mostly-Gaussian peaks) gives no gradient and can stall the fit."""
                if value > lo:
                    return value
                return min(lo + max(0.1 * peak_info["sigma"], 9 * lo), (lo + hi) / 2)  # noqa: B023 - called within this loop pass

            if peak_info["type"] == "Gaussian":
                c = peak_info["center"]
                # default window around the centre the user set, not around a seeded one
                anchor = peak_info.get("anchor_center", c)
                c_lo, c_hi = _bounds(
                    "center_min",
                    "center_max",
                    max(anchor - center_bound, 1e-6),
                    anchor + center_bound,
                    floor=1e-6,
                )
                peak_params[f"p{i}_center"].set(value=c, min=c_lo, max=c_hi)
                s_lo, s_hi = _bounds("sigma_min", "sigma_max", 0.00001, 100, floor=1e-9)
                peak_params[f"p{i}_sigma"].set(value=peak_info["sigma"], min=s_lo, max=s_hi)
            elif peak_info["type"] == "Polynomial":
                # Polynomial - use fitted coefficients if available
                degree = peak_info.get("poly_degree", 2)
                fitted_coeffs = peak_info.get("fitted_coeffs", None)

                if fitted_coeffs and len(fitted_coeffs) >= degree + 1:
                    # Use previously fitted coefficients
                    for j in range(degree + 1):
                        peak_params[f"p{i}_c{j}"].set(value=fitted_coeffs[j])
                else:
                    # Start from zero and let the fitter find the values. No bounds: counts
                    # reach 1e5, and a coefficient's size depends on the x unit (c2 * 700^2)
                    for j in range(degree + 1):
                        peak_params[f"p{i}_c{j}"].set(value=0.0)
            elif peak_info["type"] == "Linear":
                # Linear - initialize slope and intercept
                peak_params[f"p{i}_slope"].set(value=0.0)
                peak_params[f"p{i}_intercept"].set(value=0.0)
            elif peak_info["type"] == "Lorentzian":
                c = peak_info["center"]
                # default window around the centre the user set, not around a seeded one
                anchor = peak_info.get("anchor_center", c)
                c_lo, c_hi = _bounds(
                    "center_min",
                    "center_max",
                    max(anchor - center_bound, 1e-6),
                    anchor + center_bound,
                    floor=1e-6,
                )
                peak_params[f"p{i}_center"].set(value=c, min=c_lo, max=c_hi)
                s_lo, s_hi = _bounds("sigma_min", "sigma_max", 0.00001, 100, floor=1e-9)
                peak_params[f"p{i}_sigma"].set(value=peak_info["sigma"], min=s_lo, max=s_hi)
            elif peak_info["type"] == "Voigt":
                c = peak_info["center"]
                # default window around the centre the user set, not around a seeded one
                anchor = peak_info.get("anchor_center", c)
                c_lo, c_hi = _bounds(
                    "center_min",
                    "center_max",
                    max(anchor - center_bound, 1e-6),
                    anchor + center_bound,
                    floor=1e-6,
                )
                peak_params[f"p{i}_center"].set(value=c, min=c_lo, max=c_hi)
                s_lo, s_hi = _bounds("sigma_min", "sigma_max", 0.001, 100, floor=1e-9)
                peak_params[f"p{i}_sigma"].set(value=peak_info["sigma"], min=s_lo, max=s_hi)
                g_lo, g_hi = _bounds("gamma_min", "gamma_max", 0.001, 100, floor=1e-9)
                # lmfit ties Voigt gamma to sigma by default; setting a value drops
                # that tie but leaves vary=False, so gamma would stay at its start
                # value. The fix_gamma checkbox below can still freeze it.
                peak_params[f"p{i}_gamma"].set(
                    value=_gamma_start(peak_info["gamma"], g_lo, g_hi),
                    min=g_lo,
                    max=g_hi,
                    vary=True,
                )
            elif peak_info["type"] == "Skewed Gaussian":
                c = peak_info["center"]
                # default window around the centre the user set, not around a seeded one
                anchor = peak_info.get("anchor_center", c)
                c_lo, c_hi = _bounds(
                    "center_min",
                    "center_max",
                    max(anchor - center_bound, 1e-6),
                    anchor + center_bound,
                    floor=1e-6,
                )
                peak_params[f"p{i}_center"].set(value=c, min=c_lo, max=c_hi)
                s_lo, s_hi = _bounds("sigma_min", "sigma_max", 0.001, 100, floor=1e-9)
                peak_params[f"p{i}_sigma"].set(value=peak_info["sigma"], min=s_lo, max=s_hi)
                g_lo, g_hi = _bounds("gamma_min", "gamma_max", -10, 10, floor=-float("inf"))
                peak_params[f"p{i}_gamma"].set(
                    value=peak_info.get("gamma", 0.0), min=g_lo, max=g_hi
                )
            elif peak_info["type"] == "Skewed Voigt":
                c = peak_info["center"]
                # default window around the centre the user set, not around a seeded one
                anchor = peak_info.get("anchor_center", c)
                c_lo, c_hi = _bounds(
                    "center_min",
                    "center_max",
                    max(anchor - center_bound, 1e-6),
                    anchor + center_bound,
                    floor=1e-6,
                )
                peak_params[f"p{i}_center"].set(value=c, min=c_lo, max=c_hi)
                s_lo, s_hi = _bounds("sigma_min", "sigma_max", 0.001, 100, floor=1e-9)
                peak_params[f"p{i}_sigma"].set(value=peak_info["sigma"], min=s_lo, max=s_hi)
                # Here gamma is the Lorentzian width (the skew is `skew`), so it
                # takes Voigt's width bounds and must be freed from lmfit's
                # default gamma=sigma tie, as for Voigt above.
                g_lo, g_hi = _bounds("gamma_min", "gamma_max", 0.001, 100, floor=1e-9)
                peak_params[f"p{i}_gamma"].set(
                    value=_gamma_start(peak_info.get("gamma", 0.0), g_lo, g_hi),
                    min=g_lo,
                    max=g_hi,
                    vary=True,
                )
                peak_params[f"p{i}_skew"].set(value=peak_info.get("skew", 0.0), min=-10, max=10)

            params.update(peak_params)

            if peak_type in UNIT_HEIGHT:
                h_lo, h_hi = _bounds("height_min", "height_max", 0.0, np.inf, floor=0.0)
                self._set_height(params, i, peak_type, peak_info["height"], h_lo, h_hi)

            # Log resolved bounds per parameter, marking USER vs AUTO defaults
            _bound_keymap = {
                "center": ("center_min", "center_max"),
                "sigma": ("sigma_min", "sigma_max"),
                "gamma": ("gamma_min", "gamma_max"),
                "height": ("height_min", "height_max"),
            }
            _log_parts = []
            for _pname, (_kmin, _kmax) in _bound_keymap.items():
                _pkey = f"p{i}_{_pname}"
                if _pkey not in params or params[_pkey].expr:
                    continue
                _p = params[_pkey]
                _umin = "(USER)" if peak_info.get(_kmin) is not None else ""
                _umax = "(USER)" if peak_info.get(_kmax) is not None else ""
                _log_parts.append(
                    f"{_pname}={_p.value:.4g} ∈ [{_p.min:.4g}{_umin}, {_p.max:.4g}{_umax}]"
                )
            if _log_parts:
                debug_print(f"p{i} ({peak_info['type']}) " + "  ".join(_log_parts), "FITTING")

            # Each Fix checkbox freezes exactly the value in the GUI field above it
            if peak_info.get("fix_center") and f"p{i}_center" in params:
                params[f"p{i}_center"].set(vary=False)
            if peak_info.get("fix_height") and f"p{i}_height" in params:
                params[f"p{i}_height"].set(vary=False)
            if peak_info.get("fix_sigma") and f"p{i}_sigma" in params:
                params[f"p{i}_sigma"].set(vary=False)
            if peak_info.get("fix_gamma") and f"p{i}_gamma" in params:
                params[f"p{i}_gamma"].set(vary=False)

        return model, params

    @staticmethod
    def _set_height(params, i, peak_type, height, lo, hi):
        """Make p{i}_height the fitted parameter and tie lmfit's amplitude (the area) to
        it: amplitude = height / unit_height(shape parameters). Gaussian, Lorentzian and
        Voigt already carry a derived `height`; it is freed from its expression here.
        """
        prefix = f"p{i}_"
        function, names = UNIT_HEIGHT[peak_type]
        # Constraint expressions can only call functions registered with lmfit's evaluator
        params._asteval.symtable[function.__name__] = function

        name = f"{prefix}height"
        if name in params:
            params[name].set(expr="")
            params[name].set(value=height, min=lo, max=hi, vary=True)
        else:
            params.add(name, value=height, min=lo, max=hi)
        arguments = ", ".join(f"{prefix}{n}" for n in names)
        params[f"{prefix}amplitude"].set(expr=f"{name} / {function.__name__}({arguments})")

    def fit_spectrum(self, wavelengths, intensities, fit_params):
        """
        Fit a single spectrum

        Parameters:
        -----------
        wavelengths : array
            Wavelength values
        intensities : array
            Intensity values
        fit_params : dict
            Fitting parameters

        Returns:
        --------
        ModelResult: Fitting result
        """
        # Create composite model
        model, params = self.create_composite_model(fit_params)

        if model is None:
            raise ValueError("Model creation failed")

        # Strip non-finite values (nan/inf) before fitting
        finite_mask = np.isfinite(intensities)
        wl_fit = wavelengths[finite_mask]
        int_fit = intensities[finite_mask]

        if len(int_fit) == 0:
            raise ValueError("No finite data points to fit (all nan/inf)")

        # Perform fitting on finite points only
        result = model.fit(int_fit, params, x=wl_fit)

        # Attach the filtered x-axis so callers can reconstruct full-length arrays
        result.fit_x = wl_fit

        return result

    def fit_all_spectra(
        self,
        wavelengths,
        data_matrix,
        timestamps,
        fit_params,
        max_workers=None,
        use_smart_init=True,
        progress_callback=None,
    ):
        """
        Fit all spectra using parallel processing with smart parameter initialization

        Parameters:
        -----------
        wavelengths : array
            Wavelength values
        data_matrix : array
            Matrix of intensity values (time x wavelength)
        timestamps : array
            Time values
        fit_params : dict
            Fitting parameters
        max_workers : int, optional
            Maximum number of worker processes
        use_smart_init : bool
            Use previous fitting results to initialize nearby fits

        Returns:
        --------
        dict: Dictionary of fitting results
        """
        if max_workers is None:
            max_workers = min(available_cpus(), len(timestamps))

        results = {}
        completed_count = 0

        if use_smart_init:
            # Sequential fitting: each frame uses the previous successful result as
            # start values. Parallelism is incompatible with this sequential dependency.
            last_successful_result = None
            for i, (time, spectrum) in enumerate(zip(timestamps, data_matrix, strict=False)):
                current_params = self._apply_smart_init(fit_params, last_successful_result)
                args = (i, time, wavelengths, spectrum, current_params, True)
                result = self._fit_single_spectrum_worker_smart(args)
                results[i] = result
                if result and result.get("success", False):
                    last_successful_result = result
                completed_count += 1
                if progress_callback:
                    progress_callback(completed_count, len(timestamps))
        else:
            # Parallel fitting when smart init is not needed
            fit_args = [
                (i, time, wavelengths, spectrum, fit_params, False)
                for i, (time, spectrum) in enumerate(zip(timestamps, data_matrix, strict=False))
            ]
            with ProcessPoolExecutor(max_workers=max_workers) as executor:
                future_to_idx = {
                    executor.submit(self._fit_single_spectrum_worker_smart, args): args[0]
                    for args in fit_args
                }
                for future in as_completed(future_to_idx):
                    idx = future_to_idx[future]
                    try:
                        results[idx] = future.result()
                    except Exception as e:
                        print(f"Error fitting spectrum {idx}: {e}")
                        results[idx] = None
                    completed_count += 1
                    if progress_callback:
                        progress_callback(completed_count, len(fit_args))

        return results

    def _apply_smart_init(self, base_params, previous_result):
        """
        Return a copy of base_params with peak center/sigma/height seeded from
        the previous successful fit result. If previous_result is None the
        base_params are returned unchanged.
        """
        if previous_result is None:
            debug_print("Smart init: no previous result, using base params", "FITTING")
            return base_params

        import copy

        smart_params = copy.deepcopy(base_params)
        fitted_params = previous_result.get("parameters", {})

        for i, peak_model in enumerate(smart_params["peak_models"]):
            prefix = f"p{i}_"

            center_key = f"{prefix}center"
            if center_key in fitted_params:
                old_center = peak_model["center"]
                # Keep the default centre window where the user put it: seeding from the previous
                # frame would otherwise slide it along, and over a long series a peak could
                # walk a long way from its start (typed bounds still apply as they are).
                peak_model.setdefault("anchor_center", old_center)
                peak_model["center"] = fitted_params[center_key]["value"]
                debug_print(
                    f"Smart init p{i}: center {old_center:.2f} -> {peak_model['center']:.2f}",
                    "FITTING",
                )

            sigma_key = f"{prefix}sigma"
            if sigma_key in fitted_params:
                peak_model["sigma"] = fitted_params[sigma_key]["value"]

            # Height is a fitted parameter for every peak model, so it seeds directly
            height_key = f"{prefix}height"
            if height_key in fitted_params:
                peak_model["height"] = fitted_params[height_key]["value"]

        debug_print(
            f"Smart init: seeded from idx={previous_result.get('index')} t={previous_result.get('time', 0):.3f}",
            "FITTING",
        )
        return smart_params

    @staticmethod
    def _fit_single_spectrum_worker_smart(args):
        """
        Enhanced worker function for parallel fitting with smart initialization

        Parameters:
        -----------
        args : tuple
            (index, time, wavelengths, intensities, fit_params, use_smart_init)

        Returns:
        --------
        dict: Fitting result summary
        """
        idx, time, wavelengths, intensities, fit_params, use_smart_init = args

        try:
            # Create fitting instance
            fitter = FittingModels()

            # Perform fitting
            result = fitter.fit_spectrum(wavelengths, intensities, fit_params)

            # Extract key results with additional calculated parameters
            fit_summary = {
                "index": idx,
                "time": time,
                "success": result.success,
                "r_squared": getattr(result, "rsquared", None),
                "chi_squared": getattr(result, "chisqr", None),
                "reduced_chi_squared": result.redchi if hasattr(result, "redchi") else None,
                "aic": getattr(result, "aic", None),
                "bic": getattr(result, "bic", None),
                "parameters": {},
                "peak_models": fit_params.get("peak_models", []),
                "fit_x": result.fit_x,
                "fitted_curve": result.best_fit,
                "residuals": result.residual,
                "components": result.eval_components()
                if hasattr(result, "eval_components")
                else {},
                "smart_init_used": use_smart_init,
            }

            # debug_print("Eval components: " + ", ".join(fit_summary['components']), "FITTING")

            # Extract parameter values
            for param_name, param in result.params.items():
                fit_summary["parameters"][param_name] = {
                    "value": param.value,
                    "stderr": param.stderr,
                    "min": param.min,
                    "max": param.max,
                }

            # Skewed models: add the real maximum position and FWHM (height is a fitted
            # parameter, see _set_height).
            # TODO: error bars for position/fwhm (exported as NaN for now).
            # The covariance needed is available right here, before `result` is
            # discarded: `result.covar`, indexed by `result.var_names`. Needed:
            #   - numerical Jacobian J of skewed_peak_shape() with respect to this
            #     peak's varied parameters (central differences, step ~1e-4 * the
            #     parameter's stderr or value), then stderr = sqrt(diag(J C J^T)),
            #     with C the sub-matrix of result.covar for those parameters;
            #   - parameters that were fixed (not in var_names) contribute nothing;
            #   - result.covar is None when lmfit cannot estimate errors: keep NaN;
            #   - the grid in skewed_peak_shape() limits position to ~0.001*sigma,
            #     so the Jacobian step must be larger than that, or position must be
            #     refined (e.g. parabola through the three points at the maximum).
            # Monte Carlo (draw parameter sets from N(best fit, C), take the spread)
            # is the simpler alternative if the Jacobian proves noisy.
            for i, peak_model in enumerate(fit_params.get("peak_models", [])):
                if peak_model.get("type") not in SKEWED_PEAK_TYPES:
                    continue
                prefix = f"p{i}_"
                values = {
                    name[len(prefix) :]: p.value
                    for name, p in result.params.items()
                    if name.startswith(prefix)
                }
                shape = skewed_peak_shape(peak_model["type"], values)
                # Only position and fwhm: height is already a fitted parameter (with its
                # own stderr), so the grid estimate of it is not needed
                for key in ("position", "fwhm"):
                    value = shape[key]
                    fit_summary["parameters"][f"{prefix}{key}"] = {
                        "value": value,
                        "stderr": None,
                        "min": -np.inf,
                        "max": np.inf,
                    }

            return fit_summary

        except Exception as e:
            return {
                "index": idx,
                "time": time,
                "success": False,
                "error": str(e),
                "parameters": {},
                "fitted_curve": None,
                "residuals": None,
                "smart_init_used": use_smart_init,
            }


# =============================================================================
# FITTING ENGINE
# =============================================================================


class FittingEngine:
    """Orchestrates fitting operations"""

    def __init__(self):
        self.fitting_models = FittingModels()
        self.peak_detection = PeakDetector()

        # Fitting state
        self.fit_params = None
        self.fitting_results = {}
        self.current_fit_result = None
        self.fit_wavelengths = None  # Wavelengths used for last batch fit
        self.batch_settings = None  # Fit settings behind self.fitting_results

    def detect_peaks(self, wavelengths, intensities, **detection_params):
        """
        Detect peaks in spectrum

        Parameters:
        -----------
        wavelengths : array
            Wavelength values
        intensities : array
            Intensity values
        **detection_params : dict
            Peak detection parameters

        Returns:
        --------
        list: Detected peak information
        """
        debug_print(f"Detecting peaks with params: {detection_params}", "FITTING")

        peaks = self.peak_detection.detect_peaks(wavelengths, intensities, **detection_params)

        debug_print(f"Detected {len(peaks)} peaks", "FITTING")
        return peaks

    def create_fit_parameters(
        self, peak_models, background_model="Linear", poly_degree=2, center_bound=None, **kwargs
    ):
        """
        Create fitting parameters dictionary

        Parameters:
        -----------
        peak_models : list
            List of peak model dictionaries
        background_model : str
            Background model type
        poly_degree : int
            Polynomial degree for polynomial background

        Returns:
        --------
        dict: Fitting parameters
        """
        self.fit_params = {
            "peak_models": peak_models,
            "background_model": background_model,
            "poly_degree": poly_degree,
            # Resolve the default here so fit_params never holds None
            "center_bound": config.DEFAULT_CENTER_BOUND if center_bound is None else center_bound,
        }

        debug_print(
            f"Created fit parameters: {len(peak_models)} peaks, bg={background_model}", "FITTING"
        )
        return self.fit_params

    def fit_current_spectrum(self, wavelengths, intensities):
        """
        Fit current spectrum

        Parameters:
        -----------
        wavelengths : array
            Wavelength values
        intensities : array
            Intensity values

        Returns:
        --------
        ModelResult: Fitting result
        """
        if self.fit_params is None:
            raise ValueError("Fit parameters not set")

        debug_print("Fitting current spectrum", "FITTING")

        result = self.fitting_models.fit_spectrum(wavelengths, intensities, self.fit_params)

        self.current_fit_result = result

        debug_print(f"Fit complete: R²={result.rsquared:.4f}, success={result.success}", "FITTING")
        return result

    def fit_all_spectra(
        self,
        wavelengths,
        data_matrix,
        timestamps,
        fit_range=None,
        max_workers=None,
        use_smart_init=None,
        progress_callback=None,
    ):
        """
        Fit all spectra in batch

        Parameters:
        -----------
        wavelengths : array
            Wavelength values
        data_matrix : array
            Data matrix (time x wavelength)
        timestamps : array
            Time values
        fit_range : tuple, optional
            (start_idx, end_idx) for partial fitting
        max_workers : int, optional
            Number of parallel workers
        use_smart_init : bool, optional
            Use smart initialization

        Returns:
        --------
        dict: Fitting results
        """
        if self.fit_params is None:
            raise ValueError("Fit parameters not set")

        # Handle range selection
        if fit_range is not None:
            start_idx, end_idx = fit_range
            data_subset = data_matrix[start_idx : end_idx + 1, :]
            time_subset = timestamps[start_idx : end_idx + 1]
            debug_print(f"Batch fitting range: {start_idx} to {end_idx}", "FITTING")
        else:
            data_subset = data_matrix
            time_subset = timestamps
            debug_print("Batch fitting all spectra", "FITTING")

        # Use config defaults if not specified
        if max_workers is None:
            max_workers = config.MAX_WORKERS if config.USE_PARALLEL_FITTING else 1

        if use_smart_init is None:
            use_smart_init = config.USE_SMART_INIT

        debug_print(
            f"Starting batch fit: {len(time_subset)} spectra, workers={max_workers}, smart_init={use_smart_init}",
            "FITTING",
        )

        self.fit_wavelengths = wavelengths

        results = self.fitting_models.fit_all_spectra(
            wavelengths,
            data_subset,
            time_subset,
            self.fit_params,
            max_workers=max_workers,
            use_smart_init=use_smart_init,
            progress_callback=progress_callback,
        )

        # Store results (offset indices if fitting a range)
        if fit_range is not None:
            start_idx = fit_range[0]
            offset_results = {}
            for idx, result in results.items():
                offset_results[idx + start_idx] = result
            self.fitting_results = offset_results  # Replace, don't merge!
        else:
            self.fitting_results = results

        # Snapshot the settings behind these results for the H5 export. Read from
        # fit_params at save time instead, a later single-spectrum fit (which also
        # calls create_fit_parameters) would pair these results with its settings.
        self.batch_settings = {
            "background_model": self.fit_params["background_model"],
            "poly_degree": self.fit_params["poly_degree"],
            "center_bound": self.fit_params["center_bound"],
            "fit_x_min": float(np.min(wavelengths)),
            "fit_x_max": float(np.max(wavelengths)),
        }

        successful_fits = sum(1 for r in results.values() if r and r.get("success", False))
        debug_print(
            f"Batch fitting complete: {successful_fits}/{len(results)} successful", "FITTING"
        )

        failed = {idx: r for idx, r in results.items() if not (r and r.get("success", False))}
        if failed:
            debug_print(f"Failed fits ({len(failed)}):", "FITTING")
            for idx, r in sorted(failed.items()):
                if r is None:
                    debug_print(f"  idx={idx}: result is None (future raised exception)", "FITTING")
                elif "error" in r:
                    debug_print(
                        f"  idx={idx} t={r.get('time', '?'):.3f}: exception: {r['error']}",
                        "FITTING",
                    )
                else:
                    r2 = r.get("r_squared", float("nan"))
                    redchi = r.get("reduced_chi_squared", float("nan"))
                    # Detect parameters that hit their bounds
                    at_bounds = [
                        f"{name}={'min' if abs(p['value'] - p['min']) < 1e-6 else 'max'}"
                        for name, p in r.get("parameters", {}).items()
                        if abs(p["value"] - p["min"]) < 1e-6 or abs(p["value"] - p["max"]) < 1e-6
                    ]
                    bound_str = f", at bounds: {at_bounds}" if at_bounds else ""
                    debug_print(
                        f"  idx={idx} t={r.get('time', '?'):.3f}: lmfit success=False "
                        f"(R²={r2:.4f}, redchi={redchi:.4f}{bound_str})",
                        "FITTING",
                    )

        return self.fitting_results

    def has_fitting_results(self):
        """Check if any fitting results are available"""
        return len(self.fitting_results) > 0

    def clear_fitting_results(self):
        """Clear all fitting results"""
        debug_print("Clearing fitting results", "FITTING")
        self.fitting_results = {}
        self.current_fit_result = None
