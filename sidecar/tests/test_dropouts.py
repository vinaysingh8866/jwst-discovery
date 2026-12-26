"""Injected Lyman-break galaxies must survive photometry and be flagged as dropouts."""
from __future__ import annotations

from pathlib import Path
from threading import Event

import numpy as np
import polars as pl
import pytest

from jwst_pipeline.stages import STAGE_REGISTRY

from .conftest import IMAGE_SIZE, NOISE_SIGMA, PSF_SIGMA_PIX, SKY_LEVEL, _make_wcs, write_i2d

FILTERS = ("F115W", "F150W", "F200W", "F277W")


@pytest.fixture(scope="module")
def dropout_field(tmp_path_factory) -> tuple[pl.DataFrame, np.ndarray, np.ndarray]:
    """64 sources of equal brightness; every other one is absent in F115W."""
    ws = Path(tmp_path_factory.mktemp("dropouts")) / "ws"
    (ws / "raw").mkdir(parents=True)
    rng = np.random.default_rng(7)
    g = np.arange(8) * 30.0 + 23.0
    xy = np.array([(x, y) for y in g for x in g]) + rng.uniform(-2, 2, (64, 2))
    is_drop = (np.add.outer(np.arange(8), np.arange(8)) % 2 == 0).ravel()
    yy, xx = np.mgrid[0:IMAGE_SIZE, 0:IMAGE_SIZE].astype(float)
    for filt in FILTERS:
        img = SKY_LEVEL + rng.normal(0, NOISE_SIGMA, (IMAGE_SIZE, IMAGE_SIZE))
        for (x, y), drop in zip(xy, is_drop, strict=True):
            if not (drop and filt == "F115W"):
                img += 0.3 * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * PSF_SIGMA_PIX**2))
        write_i2d(ws / "raw" / f"jw09999-o001_t001_nircam_clear-{filt.lower()}_i2d.fits",
                  filt, img.astype(np.float32), _make_wcs())
    config = {
        "target_field": "SYNTHETIC", "filters": list(FILTERS), "detection_threshold": 3.0,
        "min_area": 5, "deblend_nthresh": 32, "deblend_cont": 0.005,
        "aperture_radii_arcsec": [0.16, 0.32, 0.5], "enable_lsb_detection": False,
        "enable_psf_matching": False, "enable_photoz": False,
    }
    for name in ("preprocess", "detect", "measure", "characterize"):
        STAGE_REGISTRY[name](workspace=ws, config=config, progress_callback=lambda *_: None,
                             cancel_event=Event()).run()
    cat = pl.read_parquet(ws / "catalogs" / "characterized_catalog.parquet")
    d = np.hypot(cat["x"].to_numpy()[None] - xy[:, :1], cat["y"].to_numpy()[None] - xy[:, 1:])
    assert (d.min(axis=1) < 1.5).all()
    return cat, d.argmin(axis=1), is_drop


def test_non_detections_keep_flux_and_error(dropout_field):
    cat, row, is_drop = dropout_field
    assert np.isfinite(cat["flux_F115W"].to_numpy()[row]).all()
    assert (cat["fluxerr_F115W"].to_numpy()[row] > 0).all()
    # A non-detection still has no magnitude.
    sn = cat["sn_F115W"].to_numpy()[row]
    assert np.isnan(cat["mag_F115W"].to_numpy().astype(float)[row][sn < 2]).all()


def test_injected_dropouts_are_flagged(dropout_field):
    cat, row, is_drop = dropout_field
    flag = np.array(cat["dropout_flag"].to_list())[row]
    print(f"dropouts flagged {np.sum(flag[is_drop] == 'F115W_drop')}/{is_drop.sum()}, "
          f"ordinary flagged {np.sum(flag[~is_drop] != 'none')}/{(~is_drop).sum()}")
    assert np.mean(flag[is_drop] == "F115W_drop") >= 0.95
    assert (flag[~is_drop] == "none").all()
