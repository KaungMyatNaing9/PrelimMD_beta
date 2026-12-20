import os
import shutil
from pathlib import Path

try:
    import cv2
except ImportError:  # dependency is required at runtime; retain schema/normalizer testability
    cv2 = None  # type: ignore[assignment]
import numpy as np

from app.schemas.models import BoundingBox, TemplateDefinition

ROOT = Path(__file__).resolve().parents[3]
# Corpus masters are frozen evaluation ground truth; templates derived at runtime are kept
# separate so deriving one can never mutate the benchmark.
TEMPLATE_ROOT = ROOT / "data" / "corpus" / "templates"
# Overridable so that two backends never share one registry: a second measurement server
# once matched a form to a template the first was teaching from that very form, and
# scored it through reviewer slots. Every derived template a process makes lands here.
DERIVED_ROOT = Path(os.getenv("DERIVED_TEMPLATES_DIR") or ROOT / "data" / "templates")
TEMPLATE_ROOTS = (TEMPLATE_ROOT, DERIVED_ROOT)

# Below this many geometrically-consistent matches, a "match" is noise.
MIN_GEOMETRIC_MATCHES = 8
# How many of the best-matching candidate pages get the geometric fit.
GEOMETRIC_FIT_POOL = 25
# Every page is matched at this width, whatever it was rendered or photographed at.
MATCH_WIDTH = 1200
MATCH_FEATURES = 2000


def _normalised(gray: np.ndarray) -> np.ndarray:
    h, w = gray.shape[:2]
    if w == MATCH_WIDTH:
        return gray
    return cv2.resize(gray, (MATCH_WIDTH, max(1, round(h * MATCH_WIDTH / w))))
GEOMETRIC_MATCH_POOL = 300
# Measured separation is wide: an unrelated form scores ~0.04, the right template ~1.0.
MATCH_THRESHOLD = 0.5


def _geometric_score(matches, query_keys, master_keys) -> float:
    """Fraction of descriptor matches that agree on a single geometric transform.

    Raw match counts do not discriminate between intake forms: they all share boxes,
    rules and similar type, so unrelated pages score nearly as high as the right one.
    Requiring the matches to be consistent with one homography is what separates a real
    template hit from generic form-shaped resemblance.
    """
    if cv2 is None or len(matches) < MIN_GEOMETRIC_MATCHES:
        return 0.0
    # Keep a wide pool: capping too tightly saturates every candidate at 1.0 and the
    # ranking between similar templates collapses into an arbitrary tie.
    ranked = sorted(matches, key=lambda m: m.distance)[:GEOMETRIC_MATCH_POOL]
    source = np.float32([query_keys[m.queryIdx].pt for m in ranked])
    target = np.float32([master_keys[m.trainIdx].pt for m in ranked])
    _, mask = cv2.findHomography(source, target, cv2.RANSAC, 5.0)
    if mask is None:
        return 0.0
    inliers = int(mask.sum())
    if inliers < MIN_GEOMETRIC_MATCHES:
        return 0.0
    return inliers / len(ranked)


# Lining a photograph up with a clean page. The match score above was set on clean renders.
# Against their own form's PDF, the five handwriting-set photographs score 0.25-0.63 on it
# and four of them fall under MATCH_THRESHOLD (2026-11-25). More features, a ratio test and
# a check of the printing itself replace it here, the printing checked both ways
# (2026-11-26). The right blank: 0.66+ on 111 benchmark pages given a simulated camera,
# 0.80+ on six real phone photographs. A wrong one: 0.42 at most across 12432 pairs of
# different forms' first pages, 0.43 at most for another page of the same packet. Aligned
# points land within 0.5 mm (95th percentile) on a flat page. A curled or folded page is
# not flat, and a single homography leaves 3-17 mm there that this score does not see.
ALIGN_FEATURES = 5000
ALIGN_RATIO = 0.75
MIN_ALIGNED_POINTS = 30
# The share of each page's printing that must be found on the other once lined up.
ALIGN_THRESHOLD = 0.6
# The area the target page covers on the source, as a share of the source: 0.6-1.0 for a
# photograph of the page, more when the photograph cuts the page off.
MIN_OUTLINE, MAX_OUTLINE = 0.2, 5.0
# The distance in pixels, at MATCH_WIDTH, within which a stroke counts as the target's own
# printing: 5 px of 1200 across a letter page is 0.9 mm.
INK_TOLERANCE = 5


class _Page:
    """A page reduced to what lining it up needs: its features and its printing."""

    def __init__(self, image: np.ndarray) -> None:
        self.gray = _normalised(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
        self.keys, self.desc = cv2.ORB_create(ALIGN_FEATURES).detectAndCompute(self.gray, None)
        self.ink = _ink(self.gray)


def _ink(gray: np.ndarray) -> np.ndarray:
    """Dark strokes against their surroundings: printing, rules, writing. Local, so a
    shadow across a photograph does not read as ink."""
    return cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15
    ) > 0


def page_alignment(
    source: np.ndarray | _Page, target: np.ndarray | _Page
) -> tuple[np.ndarray | None, float]:
    """Where each point of ``source`` lies on ``target``, as a map between page fractions,
    and how far the two agree once lined up: the lower of the two shares of printing found.

    Two pictures of one page: a phone photograph and the form's own PDF render, say. Page
    fractions are only comparable between the two when the photograph is framed exactly like
    the render, and a photograph never is: the page sits inside the table it lies on,
    tilted, at another scale. The share is held to ``ALIGN_THRESHOLD`` by the caller. It is
    what says the two are one form, because two different forms can still agree on a few
    dozen points (rules and common captions) but not on where their printing is.
    """
    if cv2 is None:
        raise RuntimeError("OpenCV is required for page alignment; install backend dependencies")
    a = source if isinstance(source, _Page) else _Page(source)
    b = target if isinstance(target, _Page) else _Page(target)
    if a.desc is None or b.desc is None or len(b.keys) < 2:
        return None, 0.0
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(a.desc, b.desc, k=2)
    good = [m for m, *rest in pairs if rest and m.distance < ALIGN_RATIO * rest[0].distance]
    if len(good) < MIN_ALIGNED_POINTS:
        return None, 0.0
    points_a = np.float32([a.keys[m.queryIdx].pt for m in good])
    points_b = np.float32([b.keys[m.trainIdx].pt for m in good])
    homography, mask = cv2.findHomography(points_a, points_b, cv2.RANSAC, 5.0)
    if homography is None or mask is None or int(mask.sum()) < MIN_ALIGNED_POINTS:
        return None, 0.0
    height, width = b.gray.shape
    # Pixels of the normalised source -> pixels of the normalised target, wrapped so that
    # page fractions go in and page fractions come out.
    to_pixels = np.diag([a.gray.shape[1], a.gray.shape[0], 1.0])
    to_fractions = np.diag([1.0 / width, 1.0 / height, 1.0])
    transform = to_fractions @ homography @ to_pixels
    # The target page drawn on the source must be a page: a fit that folds it into a sliver
    # or a bow tie smears the source's ink across the target and "finds" its printing.
    outline = cv2.perspectiveTransform(
        np.float32([[[0, 0]], [[1, 0]], [[1, 1]], [[0, 1]]]), np.linalg.inv(transform)
    ).astype(np.float32)
    if not cv2.isContourConvex(outline) or not MIN_OUTLINE <= cv2.contourArea(outline) <= MAX_OUTLINE:
        return None, 0.0
    lined_up = cv2.warpPerspective(a.gray, homography, (width, height), borderValue=255)
    covered = cv2.warpPerspective(np.full(a.gray.shape, 255, np.uint8), homography, (width, height)) > 0
    source_ink = _ink(lined_up) & covered
    near = np.ones((INK_TOLERANCE, INK_TOLERANCE), np.uint8)
    # Both ways: the target's printing found on the source, and the source's found on the
    # target. One way alone passes a page that is part of the other: page 1 of a packet
    # whose banner and rules page 0 repeats (0.61), or half the right form (0.94).
    found = float((b.ink & (cv2.dilate(source_ink.astype(np.uint8), near) > 0)).sum()) / max(1, int(b.ink.sum()))
    kept = float((source_ink & (cv2.dilate(b.ink.astype(np.uint8), near) > 0)).sum()) / max(1, int(source_ink.sum()))
    return transform, min(found, kept)


# Correcting the flat fit where the paper was not flat: small patches of the target are found
# on the lined-up source, coarse then fine (patch, step, search radius, in pixels at
# MATCH_WIDTH), and their shifts are smoothed into one correction across the page.
BEND_LEVELS = ((128, 64, 96), (64, 32, 16))
# A patch is placed only where it fits well, and clearly better than anywhere else near it:
# a row of identical boxes fits one row down nearly as well.
BEND_MIN_FIT = 0.5
BEND_MIN_MARGIN = 0.08
# A shift this far from its neighbours' (pixels) is a false fit, not a bend, and so is one
# no three neighbours back up.
BEND_OUTLIER = 8.0
BEND_MIN_PATCHES = 8
# A page counts as bent once three backed-up patches have moved this far (pixels, ~0.5 mm).
# A flat page keeps the flat fit exactly: correcting one anyway only added noise.
BEND_MIN_SHIFT = 3.0


class PageMap:
    """Page fractions of one picture of a page -> page fractions of another.

    The flat fit (``page_alignment``) and, where the paper was curled, bowed or folded, a
    smooth correction to it measured patch by patch (``page_map``). ``map_box`` takes this
    or a bare 3x3 matrix.
    """

    def __init__(
        self,
        homography: np.ndarray,
        source_shape: tuple[int, ...],
        target_shape: tuple[int, ...],
        points: np.ndarray | None = None,
        shifts: np.ndarray | None = None,
        sigma: float = 1.0,
    ) -> None:
        self.homography = homography  # normalised source pixels -> normalised target pixels
        self.source_shape, self.target_shape = source_shape, target_shape
        self.points, self.shifts, self.sigma = points, shifts, sigma

    def shift(self, at: np.ndarray) -> np.ndarray:
        """How far the lined-up source sits from each target point (pixels): a weighted
        mean of the nearby patches' shifts, zero where none was measured."""
        if self.points is None or self.shifts is None:
            return np.zeros_like(at)
        out = np.empty_like(at)
        for i in range(0, len(at), 2000):
            d2 = ((at[i:i + 2000, None, :] - self.points[None]) ** 2).sum(-1)
            w = np.exp(-(d2 - d2.min(1, keepdims=True)) / (2 * self.sigma ** 2))
            out[i:i + 2000] = (w[:, :, None] * self.shifts[None]).sum(1) / w.sum(1, keepdims=True)
        return out

    def __call__(self, fractions: np.ndarray) -> np.ndarray:
        source = np.asarray(fractions, float).reshape(-1, 2) * [self.source_shape[1], self.source_shape[0]]
        lined = cv2.perspectiveTransform(source.reshape(-1, 1, 2), self.homography).reshape(-1, 2)
        # The patch shifts are measured from target points, so solve target + shift(target)
        # = lined; the correction varies slowly, so a few rounds settle it.
        target = lined.copy()
        for _ in range(4):
            target = lined - self.shift(target)
        return target / [self.target_shape[1], self.target_shape[0]]


def page_map(source: np.ndarray | _Page, target: np.ndarray | _Page, transform: np.ndarray) -> PageMap:
    """``transform`` (from ``page_alignment``) corrected where the page was not flat.

    One homography describes a flat page. A photographed page is often curled at an edge,
    bowed or folded, and there the flat fit leaves 3-17 mm (camera stress test, 2026-11-26),
    enough to put a value in the box above or below its own. So the target is cut into
    patches, each found on the lined-up source near where the fit puts it, and their shifts
    become a smooth correction. A level that finds too few patches keeps the coarser map.
    """
    a = source if isinstance(source, _Page) else _Page(source)
    b = target if isinstance(target, _Page) else _Page(target)
    height, width = b.gray.shape
    homography = (
        np.diag([width, height, 1.0]) @ transform @ np.diag([1.0 / a.gray.shape[1], 1.0 / a.gray.shape[0], 1.0])
    )
    lined = cv2.warpPerspective(a.gray, homography, (width, height), borderValue=255)
    flat = found = PageMap(homography, a.gray.shape, b.gray.shape)
    bent = False
    for patch, step, search in BEND_LEVELS:
        half = patch // 2
        ys, xs = np.mgrid[half:height - half:step, half:width - half:step]
        centres = np.stack([xs.ravel(), ys.ravel()], 1)
        centres = np.array(
            [c for c in centres if b.ink[c[1] - half:c[1] + half, c[0] - half:c[0] + half].mean() >= 0.03]
        )
        if not len(centres):
            break
        predicted = found.shift(centres.astype(float))
        points, shifts = [], []
        for (x, y), (px, py) in zip(centres, predicted, strict=True):
            x0, y0 = round(float(x + px)) - half - search, round(float(y + py)) - half - search
            if x0 < 0 or y0 < 0 or x0 + patch + 2 * search > width or y0 + patch + 2 * search > height:
                continue
            fit = np.nan_to_num(cv2.matchTemplate(
                lined[y0:y0 + patch + 2 * search, x0:x0 + patch + 2 * search],
                b.gray[y - half:y + half, x - half:x + half],
                cv2.TM_CCOEFF_NORMED,
            ), nan=-1.0)
            _, best, _, (lx, ly) = cv2.minMaxLoc(fit)
            # The edge of the search is where a fit lands when the true place is beyond it.
            if best < BEND_MIN_FIT or lx in (0, fit.shape[1] - 1) or ly in (0, fit.shape[0] - 1):
                continue
            cv2.rectangle(fit, (lx - 6, ly - 6), (lx + 6, ly + 6), -1.0, -1)
            if best - fit.max() < BEND_MIN_MARGIN:
                continue
            points.append((x, y))
            shifts.append((x0 + lx + half - x, y0 + ly + half - y))
        if len(points) < BEND_MIN_PATCHES:
            break
        P, S = np.array(points, float), np.array(shifts, float)
        apart = np.hypot(*(P[:, None] - P[None]).transpose(2, 0, 1))
        keep = np.zeros(len(P), bool)
        for i in range(len(P)):
            near = (apart[i] > 0) & (apart[i] < 2.5 * step)
            keep[i] = near.sum() >= 3 and np.hypot(*(S[i] - np.median(S[near], 0))) <= BEND_OUTLIER
        if keep.sum() < BEND_MIN_PATCHES:
            break
        bent = bent or int((np.hypot(*S[keep].T) > BEND_MIN_SHIFT).sum()) >= 3
        found = PageMap(homography, a.gray.shape, b.gray.shape, P[keep], S[keep], sigma=1.5 * step)
    return found if bent else flat


def master_source(template: TemplateDefinition, artifact_root: Path) -> str | None:
    """"pdf" or "image": what a template's master pages were made from.

    Recorded on templates learned since 2026-11-25. Before that, the upload it was learned
    from says, in ``artifact_root`` or among the deleted uploads kept beside it. Otherwise
    it is not known.
    """
    if template.master_source:
        return template.master_source
    if not template.derived_from:
        return None
    folder = artifact_root / template.derived_from
    if not folder.is_dir():
        folder = artifact_root / ".deleted" / template.derived_from
    if (folder / "source.pdf").is_file():
        return "pdf"
    return "image" if any(folder.glob("source.*")) else None


def find_clean_template(
    photo: np.ndarray, artifact_root: Path
) -> tuple[TemplateDefinition, float] | None:
    """The learned form with a clean master that this photographed first page is, if any.

    The upload matcher's score refuses most real photographs (see ``ALIGN_THRESHOLD``), so a
    photograph of a form whose blank PDF the clinic already gave is learned again, from the
    photograph. This looks for that form among the templates with a PDF master, first
    pages only: a copy's page 0 is refilled onto a template's page 0. The best match is
    taken, and only above the threshold.
    """
    page = _Page(photo)
    best: tuple[TemplateDefinition, float] | None = None
    for template in registry.all():
        if master_source(template, artifact_root) != "pdf":
            continue
        master = registry.alignment_page(template.template_id, 0)
        if master is None:
            continue
        _, found = page_alignment(page, master)
        if found >= ALIGN_THRESHOLD and (best is None or found > best[1]):
            best = (template, found)
    return best


def map_box(transform: "np.ndarray | PageMap", box: BoundingBox) -> BoundingBox | None:
    """``box`` carried through ``transform`` (``page_alignment``'s matrix or a ``PageMap``),
    or None if it lands mostly off the page -- a word read on the table around a form."""
    corners = np.float32(
        [[box.x, box.y], [box.x + box.width, box.y],
         [box.x, box.y + box.height], [box.x + box.width, box.y + box.height]]
    ).reshape(-1, 1, 2)
    if isinstance(transform, PageMap):
        moved = transform(corners.reshape(-1, 2)).astype(float)
    else:
        moved = cv2.perspectiveTransform(corners, transform).reshape(-1, 2).astype(float)
    x0, y0 = (float(v) for v in moved.min(axis=0))
    x1, y1 = (float(v) for v in moved.max(axis=0))
    area = (x1 - x0) * (y1 - y0)
    cx0, cy0, cx1, cy1 = max(0.0, x0), max(0.0, y0), min(1.0, x1), min(1.0, y1)
    if area <= 0 or cx1 <= cx0 or cy1 <= cy0 or (cx1 - cx0) * (cy1 - cy0) < area / 2:
        return None
    return BoundingBox(x=cx0, y=cy0, width=_span(cx0, cx1), height=_span(cy0, cy1))


def _span(start: float, end: float) -> float:
    """``end - start``, shaved so that ``start + span`` never rounds past the page edge."""
    span = end - start
    while start + span > 1.0:
        span = float(np.nextafter(span, 0.0))
    return span


def release(template_id: str) -> bool:
    """Delete a template that was learned at runtime, and re-read the registry.

    Deriving a template *registers* it, and a registered template is matched against every
    later upload -- so a script that learns one per form to inspect it silently changes
    what the extractor reads next. Surveying seven forms once left seventeen behind, and
    two Gate 3 figures were reported against that polluted registry before anyone noticed.
    Anything that derives a template for a look, rather than to keep, has to be able to put
    it back, and a person who learns a bad one should be able to remove it.

    Only the derived range can be deleted. The corpus templates are evidence and are not
    ours to remove at runtime.

    A template whose folder has already gone can still be *live in memory*: the registry
    caches what it loaded, so an entry whose directory was removed without a reload keeps
    being matched against uploads while this refused to delete it -- a phantom template,
    influencing every reading and removable only by restarting the server. Found exactly
    that (a stale T51) during the 2026-09-11 stabilisation pass. Reloading clears it,
    because `load()` rebuilds the map from disk.
    """
    folder = DERIVED_ROOT / template_id
    if not folder.is_dir():
        # A phantom has no folder under *any* root. Testing only the derived root would
        # report a corpus template as released: those live elsewhere on disk and are not
        # ours to remove, which is the whole point of the check above.
        on_disk = any((root / template_id).is_dir() for root in TEMPLATE_ROOTS)
        known = any(t.template_id == template_id for t in registry.all())
        if known and not on_disk:
            registry.load()
            return True
        return False
    shutil.rmtree(folder)
    registry.load()
    return True


class TemplateRegistry:
    def __init__(self) -> None:
        self._templates: dict[str, TemplateDefinition] = {}
        # ORB keypoints and descriptors of each master, computed once per template rather
        # than once per upload per template. With fifty templates registered, recomputing
        # them made every analysis take fifteen seconds instead of two, all of it spent
        # re-reading and re-describing the same fifty images.
        self._features: dict[str, tuple[list, np.ndarray]] = {}
        # The same for lining a photograph up with a master (``page_alignment``).
        self._alignment: dict[str, _Page | None] = {}

    def load(self) -> None:
        self._templates = {}
        self._features = {}
        self._alignment = {}
        for root in TEMPLATE_ROOTS:
            for path in root.glob("T*/template.json"):
                definition = TemplateDefinition.model_validate_json(path.read_text())
                self._templates[definition.template_id] = definition

    def get(self, template_id: str) -> TemplateDefinition:
        if not self._templates:
            self.load()
        return self._templates[template_id]

    def has(self, template_id: str) -> bool:
        """Whether this id is one the registry can actually hand over.

        An analysis remembers the template it matched when it was read, and that template
        can be gone by the time someone asks for a copy of the form.
        """
        if not self._templates:
            self.load()
        return template_id in self._templates

    def all(self) -> list[TemplateDefinition]:
        if not self._templates:
            self.load()
        return list(self._templates.values())

    def match(
        self, image: np.ndarray, hint: str | None = None
    ) -> tuple[TemplateDefinition | None, float]:
        """Identify the template a page came from, with its measured confidence."""
        definition, _, score = self.match_page(image, hint)
        return definition, score

    def match_page(
        self, image: np.ndarray, hint: str | None = None
    ) -> tuple[TemplateDefinition | None, int, float]:
        """Identify the template a page came from, and *which page* of it.

        A photograph of page 3 of a packet was matched against every template's page 0
        and, when it matched at all, read through page 0's slots: on the benchmark the
        thirteen later-page images read at 44-72% against 78% for first pages. Every
        stored master page is a candidate now.

        A ``hint`` narrows the search to one template; it does **not** assert a match.
        The returned score is always measured against the image, so a caller naming the
        wrong template gets a low score rather than false certainty.
        """
        if cv2 is None:
            raise RuntimeError(
                "OpenCV is required for template matching; install backend dependencies"
            )
        if hint:
            try:
                candidates = [self.get(hint)]
            except KeyError:
                return None, 0, 0.0
        else:
            candidates = self.all()

        # ORB feature matching against the stored blank masters; a completed form retains
        # its frame and captions. Both sides are brought to one width first: a master is
        # rendered at 1224 px across and a photograph arrives at 1275, and that four
        # percent was enough to halve the geometric agreement -- 30 of 111 benchmark
        # photographs scored 0.05-0.5 against their own template and were read zero-shot.
        # Normalised, with 2,000 features, all thirty score 0.72-1.0.
        gray = _normalised(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
        orb = cv2.ORB_create(MATCH_FEATURES)
        keys, desc = orb.detectAndCompute(gray, None)
        if desc is None:
            return None, 0, 0.0
        matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
        # Every template's first page identifies a packet; a later page is a candidate
        # only if it has slots, since an empty page cannot be read through anyway. The
        # geometric fit is the expensive part (~20 ms each), so it runs only for the
        # candidates with the most raw descriptor matches: with 108 templates and up to
        # five pages each, fitting every page took twelve seconds per upload.
        pool = []
        for definition in candidates:
            for page in definition.pages:
                if page.page_index and not page.fields:
                    continue
                features = self._master_features(definition.template_id, page.page_index, orb)
                if features is None:
                    continue
                mk, md = features
                matches = matcher.match(desc, md)
                pool.append((len(matches), definition, page.page_index, matches, mk))
        pool.sort(key=lambda item: item[0], reverse=True)
        best: tuple[TemplateDefinition | None, int, float] = (None, 0, 0.0)
        for _, definition, page_index, matches, mk in pool[:GEOMETRIC_FIT_POOL]:
            score = _geometric_score(matches, keys, mk)
            if score > best[2]:
                best = (definition, page_index, score)
        return best

    def alignment_page(self, template_id: str, page_index: int) -> "_Page | None":
        """A master page prepared for ``page_alignment``, computed once per template page."""
        key = f"{template_id}/{page_index}"
        if key not in self._alignment:
            master = cv2.imread(str(canonical_image_path(template_id, page_index)))
            self._alignment[key] = _Page(master) if master is not None else None
        return self._alignment[key]

    def _master_features(
        self, template_id: str, page_index: int, orb
    ) -> tuple[list, np.ndarray] | None:
        key = f"{template_id}/{page_index}"
        if key not in self._features:
            master = cv2.imread(str(canonical_image_path(template_id, page_index)))
            if master is None:
                return None
            mk, md = orb.detectAndCompute(
                _normalised(cv2.cvtColor(master, cv2.COLOR_BGR2GRAY)), None
            )
            if md is None:
                return None
            self._features[key] = (mk, md)
        return self._features[key]


registry = TemplateRegistry()


def preview_name(page_index: int) -> str:
    """Page 0 keeps the plain name so every template learned before pages existed
    still resolves; later pages are numbered."""
    return "blank_preview.png" if page_index == 0 else f"blank_preview_p{page_index}.png"


def canonical_image_path(template_id: str, page_index: int = 0) -> Path:
    name = preview_name(page_index)
    for root in TEMPLATE_ROOTS:
        candidate = root / template_id / name
        if candidate.exists():
            return candidate
    return TEMPLATE_ROOT / template_id / name


def align_to_template(image: np.ndarray, template_id: str) -> tuple[np.ndarray, float]:
    """Return canonical-sized image. Falls back safely to aspect resize if registration is weak."""
    if cv2 is None:
        raise RuntimeError(
            "OpenCV is required for template alignment; install backend dependencies"
        )
    master = cv2.imread(str(canonical_image_path(template_id)))
    if master is None:
        raise FileNotFoundError(f"master image missing for {template_id}")
    target_h, target_w = master.shape[:2]
    source = cv2.resize(image, (target_w, target_h))
    orb = cv2.ORB_create(1800)
    a_k, a_d = orb.detectAndCompute(cv2.cvtColor(source, cv2.COLOR_BGR2GRAY), None)
    b_k, b_d = orb.detectAndCompute(cv2.cvtColor(master, cv2.COLOR_BGR2GRAY), None)
    if a_d is None or b_d is None:
        return source, 0.45
    matches = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(a_d, b_d)
    if len(matches) < 8:
        return source, 0.50
    matches = sorted(matches, key=lambda m: m.distance)[:100]
    p1 = np.float32([a_k[m.queryIdx].pt for m in matches])
    p2 = np.float32([b_k[m.trainIdx].pt for m in matches])
    homography, mask = cv2.findHomography(p1, p2, cv2.RANSAC, 5.0)
    if homography is None or mask is None or int(mask.sum()) < 8:
        return source, 0.55
    warped = cv2.warpPerspective(
        source, homography, (target_w, target_h), borderValue=(255, 255, 255)
    )
    return warped, min(0.98, 0.55 + float(mask.mean()) * 0.4)
