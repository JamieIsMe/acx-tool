"""Edge-based, scale-tolerant icon matching for changing backgrounds and partial occlusion."""

from pathlib import Path

import cv2
import numpy as np

DEFAULT_SCALES = (0.7, 0.78, 0.88, 1.0, 1.12, 1.25, 1.4, 1.6)
MIN_EDGE_PIXELS = 12


def _edge_bins(gray, mask=None):
    """Extract Canny edges split into 4 undirected Sobel angle bins (0/45/90/135 deg)."""
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(blur, 35, 105) > 0
    if mask is not None:
        edges = edges & mask
    gx = cv2.Sobel(blur, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(blur, cv2.CV_32F, 0, 1, ksize=3)
    angle = np.rad2deg(np.arctan2(gy, gx)) % 180.0
    bins = np.round(angle / 45.0).astype(np.int32) % 4
    return [(edges & (bins == i)).astype(np.float32) for i in range(4)]


class IconMatcher:
    """Matches one or more ordered icon templates against a greyscale image."""

    def __init__(self, path, scales=DEFAULT_SCALES, min_score=0.5, tolerance=2):
        paths = [path] if isinstance(path, (str, Path)) else list(path)
        if not paths:
            raise ValueError("At least one template image is required")
        self.paths = tuple(Path(template) for template in paths)
        self.path = self.paths[0]
        self.scales = tuple(scales)
        self.min_score = float(min_score)
        self.tolerance = max(0, int(tolerance))

        self._template_groups = []
        for template_path in self.paths:
            raw = cv2.imread(str(template_path), cv2.IMREAD_UNCHANGED)
            if raw is None:
                raise ValueError(f"Could not read template image: {template_path}")
            self._template_groups.append(self._build_templates(raw))
        k = 2 * self.tolerance + 1
        self._kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)) if self.tolerance > 0 else None

    def _build_templates(self, raw):
        has_alpha = raw.ndim == 3 and raw.shape[2] == 4 and (raw[:, :, 3] < 250).any()
        if has_alpha:
            ys, xs = np.where(raw[:, :, 3] > 128)
            if len(ys) == 0:
                ys, xs = np.where(raw[:, :, 3] > 0)
            if len(ys) == 0:
                return []
            crop = raw[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
            alpha0 = crop[:, :, 3]
            gray0 = cv2.cvtColor(crop[:, :, :3], cv2.COLOR_BGR2GRAY)
        else:
            alpha0 = None
            gray0 = cv2.cvtColor(raw[:, :, :3], cv2.COLOR_BGR2GRAY) if raw.ndim == 3 else raw

        templates = []
        erode_ker = np.ones((3, 3), np.uint8)
        for scale in self.scales:
            interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
            gray = cv2.resize(gray0, None, fx=scale, fy=scale, interpolation=interp)
            if gray.shape[0] < 3 or gray.shape[1] < 3:
                continue

            if alpha0 is not None:
                alpha = cv2.resize(alpha0, (gray.shape[1], gray.shape[0]), interpolation=interp)
                padded = cv2.copyMakeBorder(alpha, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
                silhouette = [b[1:-1, 1:-1] for b in _edge_bins(padded)]
                inner_mask = cv2.erode((alpha > 128).astype(np.uint8), erode_ker) > 0
                inner = _edge_bins(gray, mask=inner_mask)
                bins = [np.maximum(silhouette[i], inner[i]) for i in range(4)]
            else:
                bins = _edge_bins(gray)

            counts = [float(b.sum()) for b in bins]
            total = sum(counts)
            if total < MIN_EDGE_PIXELS:
                continue

            weights = [c / total for c in counts]
            templates.append((gray.shape[0], gray.shape[1], bins, weights, total))
        return templates

    def find(self, gray):
        """Search templates in order; the first one meeting the threshold wins."""
        if gray is None or gray.size == 0 or not any(self._template_groups):
            return 0.0, None
        if gray.ndim == 3:
            gray = cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)

        screen_bins = _edge_bins(gray)
        dilated = [cv2.dilate(b, self._kernel) if self._kernel is not None else b for b in screen_bins]
        integrals = [cv2.integral(d) for d in dilated]

        sh, sw = gray.shape[:2]
        overall_score = 0.0
        for templates in self._template_groups:
            group_score = 0.0
            group_box = None
            for th, tw, tbins, weights, total in templates:
                if th > sh or tw > sw:
                    continue
                vh, vw = sh - th + 1, sw - tw + 1
                cover = np.zeros((vh, vw), dtype=np.float32)
                for d, tb in zip(dilated, tbins):
                    if tb.any():
                        cover += cv2.matchTemplate(d, tb, cv2.TM_CCORR)
                cover /= total

                area = float(th * tw)
                chance = np.zeros((vh, vw), dtype=np.float32)
                for integ, weight in zip(integrals, weights):
                    if weight > 0.0:
                        window_sum = integ[th:, tw:] - integ[:-th, tw:] - integ[th:, :-tw] + integ[:-th, :-tw]
                        chance += (weight / area) * window_sum.astype(np.float32)

                score_map = (cover - chance) / (1.0 - chance + 1e-3)
                _, mx, _, loc = cv2.minMaxLoc(score_map)
                if mx > group_score:
                    group_score = float(mx)
                    group_box = (int(loc[0]), int(loc[1]), int(tw), int(th))

            if group_score >= self.min_score:
                return group_score, group_box
            overall_score = max(overall_score, group_score)

        return overall_score, None
