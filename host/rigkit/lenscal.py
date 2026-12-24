# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Lens calibration for the cameras: focal length, picture centre and distortion from a printed board.

A wide lens bends straight lines, more towards the edge of the picture, so a movement of so many
pixels is not the same distance everywhere. Calibrating the lens once per camera (and again after its
focus ring is touched) lets tag positions be worked out in millimetres wherever the tag is.

    board = lenscal.make_board()                              # 6 x 4 tags of 32 mm
    lenscal.board_pdf(board, "lens_board.pdf")                # US Letter, 0.75 in margins; print at 100 %, check the bars
    lenscal.tags_pdf("tags.pdf", ids=range(12), tag_mm=20)    # loose tags to cut out, with the same bars
    board = lenscal.make_board(tag_mm=31.8, gap_mm=7.95)      # the sizes as measured on the print
    views = lenscal.views_from_video("cam_0_board.avi", board)   # the board shown to the camera from all sides
    lens = lenscal.calibrate(views, (1280, 720))
    cfg = lenscal.to_config(cfg, "cam_0", lens, date="2027-01-05")

The board is a grid of AprilTags, found with the same detector as the tags in the case. Every tag is
known by its number, so a view counts even when part of the board is outside the picture, which is what
it takes to cover the corners of a wide lens.

Three lens models are fitted: ``pinhole`` (three radial and two tangential terms), ``rational`` (six
radial terms, for strong distortion) and ``fisheye`` (equidistant, for very wide lenses). ``calibrate``
keeps the simplest one whose error is within 15 % (assumed margin) of the best. The result is a plain
dict, stored under the camera's ``calibration`` in the configuration, where ``caltrack.history``
follows it from session to session.

Needs OpenCV (``opencv-python``). The limits in ``judge`` are assumed starting values.
"""

from __future__ import annotations

import numpy as np

from .camera import _FAMILIES, _cv2, to_gray

MODELS = ("fisheye", "pinhole", "rational")     # from the fewest terms to the most
MODEL_MARGIN = 1.15                             # assumed: a simpler model within this factor of the best error is kept
LIMITS = {"views_min": 10, "coverage_min": 0.6, "rms_px_max": 1.0}     # all assumed


# ---- the board ------------------------------------------------------------------------------------------

def make_board(cols: int = 6, rows: int = 4, tag_mm: float = 32.0, gap_mm: float = 8.0, first_id: int = 100,
               family: str = "tag36h11") -> dict:
    """A grid of AprilTags numbered row by row from ``first_id`` (100, so that the board's tags are not
    taken for tags in the case). Sizes are those of the printed sheet: measure them after printing."""
    return {"cols": int(cols), "rows": int(rows), "tag_mm": float(tag_mm), "gap_mm": float(gap_mm),
            "first_id": int(first_id), "family": family}


def board_size_mm(board: dict) -> tuple[float, float]:
    step = board["tag_mm"] + board["gap_mm"]
    return board["cols"] * step - board["gap_mm"], board["rows"] * step - board["gap_mm"]


def tag_corners_mm(board: dict, tag_id: int) -> np.ndarray | None:
    """The four corners of one tag on the board in millimetres (x to the right, y down, z = 0), in the
    order the detector gives them: top left, top right, bottom right, bottom left."""
    k = int(tag_id) - board["first_id"]
    if not 0 <= k < board["cols"] * board["rows"]:
        return None
    step, s = board["tag_mm"] + board["gap_mm"], board["tag_mm"]
    x, y = (k % board["cols"]) * step, (k // board["cols"]) * step
    return np.array([[x, y, 0], [x + s, y, 0], [x + s, y + s, 0], [x, y + s, 0]], dtype=np.float64)


def _cells(board: dict, tag_id: int) -> np.ndarray:
    cv2 = _cv2()
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, _FAMILIES[board["family"]]))
    return cv2.aruco.generateImageMarker(dictionary, int(tag_id), dictionary.markerSize + 2) > 127     # True: white cell


def board_image(board: dict, px_per_mm: float = 8.0, margin_mm: float | None = None) -> np.ndarray:
    """The board as a grey picture (for tests and for showing on a screen), white margin around it."""
    cv2 = _cv2()
    margin = board["gap_mm"] if margin_mm is None else margin_mm
    w_mm, h_mm = board_size_mm(board)
    img = np.full((int(round((h_mm + 2 * margin) * px_per_mm)), int(round((w_mm + 2 * margin) * px_per_mm))), 255, np.uint8)
    side = int(round(board["tag_mm"] * px_per_mm))
    for k in range(board["cols"] * board["rows"]):
        corner = tag_corners_mm(board, board["first_id"] + k)[0]
        x0, y0 = (int(round((corner[0] + margin) * px_per_mm)), int(round((corner[1] + margin) * px_per_mm)))
        cells = _cells(board, board["first_id"] + k).astype(np.uint8) * 255
        img[y0:y0 + side, x0:x0 + side] = cv2.resize(cells, (side, side), interpolation=cv2.INTER_NEAREST)
    return img


# ---- sheets to print: the board, and loose tags ------------------------------------------------------------

PAPERS = {"letter": (215.9, 279.4), "legal": (215.9, 355.6), "tabloid": (279.4, 431.8),          # width, height in mm, upright
          "a5": (148.0, 210.0), "a4": (210.0, 297.0), "a3": (297.0, 420.0)}
MIN_MARGIN_IN = 0.75        # no sheet is laid out with less: printers do not print to the paper's edge
_FOOT_GAP, _FOOT_ROW, _FOOT_TEXT = 5.0, 6.0, 3.0      # mm: space above the scale bars, height of a row of them, text height


def _paper(paper) -> tuple[float, float]:
    if isinstance(paper, str):
        if paper.lower() not in PAPERS:
            raise ValueError(f"paper '{paper}' is not known: use one of {', '.join(PAPERS)} or (width_mm, height_mm)")
        return PAPERS[paper.lower()]
    w, h = float(paper[0]), float(paper[1])
    return (min(w, h), max(w, h))


def _wrap(text: str, width_mm: float, size_mm: float) -> list[str]:
    """The text in lines that fit the width (a letter is taken as 0.62 of the text's height wide, a little
    more than this typeface's average, so a line stays inside the margin)."""
    per_line = max(int(width_mm / (0.62 * size_mm)), 8)
    lines, line = [], ""
    for word in text.split():
        if line and len(line) + 1 + len(word) > per_line:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    return lines + [line]


def _foot_height(beside: bool, lines: int) -> float:
    return _FOOT_GAP + (1 if beside else 2) * _FOOT_ROW + lines * (_FOOT_TEXT + 1.5)


def _page(content_w: float, content_h: float, paper, margin_in: float, landscape: bool | None, what: str, caption: str = "",
          wide_first: bool | None = None):
    """Page size (mm), margin (mm), whether the two scale bars sit side by side, and the caption in lines
    that fit, for content of the given size with the bars and the caption under it."""
    if margin_in < MIN_MARGIN_IN:
        raise ValueError(f"a margin of {margin_in:g} in is under the {MIN_MARGIN_IN:g} in that every sheet keeps")
    margin = margin_in * 25.4
    short, long_ = _paper(paper)
    wide_first = content_w >= content_h if wide_first is None else wide_first
    tried = []
    for wide in ([landscape] if landscape is not None else [wide_first, not wide_first]):
        page = (long_, short) if wide else (short, long_)
        room_w, room_h = page[0] - 2 * margin, page[1] - 2 * margin
        beside = room_w >= 100.0 + 14.0 + 101.6 + 10.0                 # both bars with their labels in one row
        lines = _wrap(caption, room_w, _FOOT_TEXT)
        foot = _foot_height(beside, len(lines))
        tried.append((room_w, room_h - foot))
        if content_w <= room_w + 1e-6 and content_h + foot <= room_h + 1e-6 and room_w >= 101.6 + 1.5 + 0.62 * _FOOT_TEXT * 4:       # the 4 in bar and its label
            return page, margin, beside, lines
    best = max(tried, key=lambda r: min(r[0] / content_w, r[1] / content_h))
    raise ValueError(f"{what} of {content_w:.0f} x {content_h:.0f} mm does not fit {paper} paper with {margin_in:g} in margins: "
                     f"there is room for {best[0]:.0f} x {best[1]:.0f} mm above the scale bars. Use smaller or fewer tags, or larger paper")


def _foot(sheet: dict, top: float, lines: list[str]) -> None:
    """The scale bars (100 mm and 4 in) and the caption's lines, from ``top`` down, inside the margins."""
    x0 = sheet["margin_mm"]
    rows = [[(100.0, "100 mm"), (101.6, "4 in")]] if sheet["bars_beside"] else [[(100.0, "100 mm")], [(101.6, "4 in")]]
    y = top + _FOOT_GAP
    for row in rows:
        x = x0
        for length, label in row:
            sheet["bars"].append({"x": x, "y": y + 2.0, "length_mm": length, "label": label})
            x += length + 14.0
        y += _FOOT_ROW
    for line in lines:
        sheet["texts"].append({"x": x0, "y": y + _FOOT_TEXT, "size_mm": _FOOT_TEXT, "text": line})
        y += _FOOT_TEXT + 1.5


def board_sheet(board: dict, paper="letter", margin_in: float = MIN_MARGIN_IN, landscape: bool | None = None) -> dict:
    """The page that carries the board: where every tag, both scale bars and the text go, in millimetres
    from the page's top left corner. ``paper``: a name from ``PAPERS`` (default US Letter) or
    (width_mm, height_mm). ``margin_in``: clear margin on every side, 0.75 in or more. ``landscape``:
    None picks the way round that fits. The board sits centred in the space above the bars."""
    w_mm, h_mm = board_size_mm(board)
    last = board["first_id"] + board["cols"] * board["rows"] - 1
    caption = (f"Print at 100 % (actual size, no scaling) and check both bars with a ruler. Tags {board['first_id']} to {last} "
               f"({board['family']}), {board['tag_mm']:g} mm, {board['gap_mm']:g} mm apart.")
    page, margin, beside, lines = _page(w_mm, h_mm, paper, margin_in, landscape, "a board", caption)
    foot = _foot_height(beside, len(lines))
    x_off = (page[0] - w_mm) / 2
    y_off = margin + (page[1] - 2 * margin - foot - h_mm) / 2
    sheet = {"page_mm": page, "margin_mm": margin, "bars_beside": beside, "family": board["family"], "tags": [], "bars": [],
             "texts": [], "guides": [], "title": "Lens calibration board"}
    for k in range(board["cols"] * board["rows"]):
        corner = tag_corners_mm(board, board["first_id"] + k)[0]
        sheet["tags"].append({"id": board["first_id"] + k, "x": x_off + corner[0], "y": y_off + corner[1], "size_mm": board["tag_mm"]})
    _foot(sheet, y_off + h_mm, lines)
    return sheet


def tag_sheets(ids, tag_mm: float, gap_mm: float | None = None, paper="letter", margin_in: float = MIN_MARGIN_IN,
               landscape: bool | None = None, family: str = "tag36h11", labels: dict | None = None) -> list[dict]:
    """Pages of loose tags to cut out and stick on things (the case, a part, an arm): each tag of
    ``tag_mm`` with white around it, its number and size printed under it, and a thin grey frame to cut
    along. ``gap_mm`` between tags defaults to a quarter of a tag, 6 mm at least. ``labels`` maps a tag's
    number to a word printed beside its number. As many pages as the tags need; every page has the scale
    bars. The size to enter in the configuration is the printed black square's side, measured."""
    ids = [int(i) for i in ids]
    if not ids:
        raise ValueError("no tags asked for")
    gap = float(gap_mm) if gap_mm is not None else max(tag_mm / 4.0, 6.0)
    text_mm = 2.6
    pitch_x, pitch_y = tag_mm + gap, tag_mm + gap + text_mm + 1.5           # a tag's cell: white all round, its label under it
    caption = f"Print at 100 % (actual size, no scaling) and check both bars with a ruler. {family}, {tag_mm:g} mm. Page 00."
    page, margin, beside, lines = _page(pitch_x, pitch_y, paper, margin_in, landscape, "a tag", caption, wide_first=False)
    foot = _foot_height(beside, len(lines))
    cols = int((page[0] - 2 * margin + 1e-6) // pitch_x)
    rows = int((page[1] - 2 * margin - foot + 1e-6) // pitch_y)
    sheets = []
    for start in range(0, len(ids), cols * rows):
        part = ids[start:start + cols * rows]
        sheet = {"page_mm": page, "margin_mm": margin, "bars_beside": beside, "family": family, "tags": [], "bars": [], "texts": [],
                 "guides": [], "title": "AprilTags"}
        for k, tag_id in enumerate(part):
            cell_x, cell_y = margin + (k % cols) * pitch_x, margin + (k // cols) * pitch_y
            x, y = cell_x + gap / 2, cell_y + gap / 2
            sheet["tags"].append({"id": tag_id, "x": x, "y": y, "size_mm": float(tag_mm)})
            word = (labels or {}).get(tag_id, (labels or {}).get(str(tag_id), ""))
            text = f"{tag_id}  {tag_mm:g} mm" + (f"  {word}" if word else "")
            size = min(text_mm, (pitch_x - 1.0) / (0.62 * len(text)))       # shrunk to stay inside the tag's own cell
            if size < 1.6:
                size, text = 1.6, text[:int((pitch_x - 1.0) / (0.62 * 1.6))]
            sheet["texts"].append({"x": cell_x + 0.5, "y": y + tag_mm + gap / 2 + text_mm - 0.4, "size_mm": size, "text": text})
            sheet["guides"].append({"x": cell_x, "y": cell_y, "w": pitch_x, "h": pitch_y})
        used = margin + ((len(part) - 1) // cols + 1) * pitch_y
        number = f" Page {len(sheets) + 1}." if len(ids) > cols * rows else ""
        _foot(sheet, used, _wrap(caption.replace(" Page 00.", number), page[0] - 2 * margin, _FOOT_TEXT))
        sheets.append(sheet)
    return sheets


def _runs(cells: np.ndarray):
    """The white cells of a tag as (row, first column, count) stretches, so that a row's neighbours are one piece."""
    for r, row in enumerate(cells):
        c = 0
        while c < len(row):
            if row[c]:
                start = c
                while c < len(row) and row[c]:
                    c += 1
                yield r, start, c - start
            else:
                c += 1


def _shapes(sheet: dict):
    """Everything on a sheet as filled rectangles (x, y, w, h, colour) and texts, in millimetres."""
    rects = []
    for g in sheet["guides"]:
        line = 0.15
        rects += [(g["x"], g["y"], g["w"], line, "#bbbbbb"), (g["x"], g["y"] + g["h"] - line, g["w"], line, "#bbbbbb"),
                  (g["x"], g["y"], line, g["h"], "#bbbbbb"), (g["x"] + g["w"] - line, g["y"], line, g["h"], "#bbbbbb")]
    for tag in sheet["tags"]:
        cells = _cells({"family": sheet["family"]}, tag["id"])
        cell = tag["size_mm"] / cells.shape[0]
        rects.append((tag["x"], tag["y"], tag["size_mm"], tag["size_mm"], "#000000"))
        for r, c, n in _runs(cells):                    # a hair's overlap downwards, so that no dark line shows between rows
            rects.append((tag["x"] + c * cell, tag["y"] + r * cell, n * cell, cell + (0.02 if r + 1 < cells.shape[0] and cells[r + 1, c:c + n].any() else 0.0), "#ffffff"))
    texts = list(sheet["texts"])
    for bar in sheet["bars"]:
        rects += [(bar["x"], bar["y"], bar["length_mm"], 0.5, "#000000"), (bar["x"], bar["y"] - 1.5, 0.3, 3.5, "#000000"),
                  (bar["x"] + bar["length_mm"] - 0.3, bar["y"] - 1.5, 0.3, 3.5, "#000000")]
        texts.append({"x": bar["x"] + bar["length_mm"] + 1.5, "y": bar["y"] + 1.3, "size_mm": _FOOT_TEXT, "text": bar["label"]})
    return rects, texts


def sheet_svg(sheet: dict) -> str:
    """A sheet as a drawing in true size."""
    w, h = sheet["page_mm"]
    rects, texts = _shapes(sheet)
    parts = [f"<svg xmlns='http://www.w3.org/2000/svg' width='{w:g}mm' height='{h:g}mm' viewBox='0 0 {w:g} {h:g}'>"
             f"<rect width='100%' height='100%' fill='#ffffff'/>"]
    parts += [f"<rect x='{x:.3f}' y='{y:.3f}' width='{rw:.3f}' height='{rh:.3f}' fill='{colour}'/>" for x, y, rw, rh, colour in rects]
    parts += [f"<text x='{t['x']:.3f}' y='{t['y']:.3f}' font-family='sans-serif' font-size='{t['size_mm']:g}' fill='#000000'>{t['text']}</text>"
              for t in texts]
    return "".join(parts) + "</svg>"


def _figure(sheet: dict):
    from matplotlib.figure import Figure
    from matplotlib.patches import Rectangle

    w, h = sheet["page_mm"]
    fig = Figure(figsize=(w / 25.4, h / 25.4), facecolor="white")
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, w)
    ax.set_ylim(h, 0)
    ax.axis("off")
    rects, texts = _shapes(sheet)
    for x, y, rw, rh, colour in rects:
        ax.add_patch(Rectangle((x, y), rw, rh, facecolor=colour, edgecolor="none", linewidth=0, antialiased=False))
    for t in texts:
        ax.text(t["x"], t["y"], t["text"], fontsize=t["size_mm"] * 72 / 25.4, color="black", va="baseline", ha="left")
    return fig


def sheet_pdf(sheets, path) -> None:
    """Write one sheet, or a list of them, as a PDF whose pages are the paper's size: printed at 100 % the
    tags have their stated sizes."""
    from matplotlib.backends.backend_pdf import PdfPages

    sheets = [sheets] if isinstance(sheets, dict) else list(sheets)
    with PdfPages(str(path), metadata={"Title": sheets[0]["title"], "Creator": "rigkit.lenscal", "Producer": "", "CreationDate": None}) as pdf:
        for sheet in sheets:
            pdf.savefig(_figure(sheet))


def sheet_image(sheet: dict, dpi: float = 150.0) -> np.ndarray:
    """A sheet as a grey picture at ``dpi`` dots per inch: what a printer would put on the paper."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    fig = _figure(sheet)
    fig.set_dpi(dpi)
    canvas = FigureCanvasAgg(fig)
    canvas.draw()
    return np.asarray(canvas.buffer_rgba())[:, :, :3].mean(axis=2).astype(np.uint8)


def board_pdf(board: dict, path, paper="letter", margin_in: float = MIN_MARGIN_IN, landscape: bool | None = None) -> dict:
    """Write the board as a PDF to print at 100 % (default: US Letter, 0.75 in margins) and return its sheet.
    The page has two bars, 100 mm and 4 in, to check with a ruler that nothing was scaled."""
    sheet = board_sheet(board, paper, margin_in, landscape)
    sheet_pdf(sheet, path)
    return sheet


def board_svg(board: dict, paper="letter", margin_in: float = MIN_MARGIN_IN, landscape: bool | None = None) -> str:
    """The board as a drawing in true size, laid out as ``board_pdf`` does it."""
    return sheet_svg(board_sheet(board, paper, margin_in, landscape))


def tags_pdf(path, ids, tag_mm: float, **options) -> list[dict]:
    """Write loose tags to cut out as a PDF to print at 100 % (``tag_sheets`` for the options) and return its sheets."""
    sheets = tag_sheets(ids, tag_mm, **options)
    sheet_pdf(sheets, path)
    return sheets


# ---- finding the board in pictures ----------------------------------------------------------------------

def find_board(frame: np.ndarray, board: dict, min_tags: int = 4) -> dict | None:
    """The board's tags in one picture: ``object_mm`` (N x 3) and ``image_px`` (N x 2), four points per
    tag, corners refined to a fraction of a pixel. None when fewer than ``min_tags`` tags are found."""
    cv2 = _cv2()
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, _FAMILIES[board["family"]]))
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    gray = to_gray(frame)
    corners, ids, _ = cv2.aruco.ArucoDetector(dictionary, params).detectMarkers(gray)
    obj, img, found = [], [], []
    for c, i in zip(corners, [] if ids is None else ids.flatten()):
        where = tag_corners_mm(board, int(i))
        if where is not None and int(i) not in found:
            obj.append(where)
            img.append(c.reshape(4, 2))
            found.append(int(i))
    if len(found) < min_tags:
        return None
    return {"object_mm": np.concatenate(obj).astype(np.float64), "image_px": np.concatenate(img).astype(np.float64),
            "tags": found, "sharpness": float(cv2.Laplacian(gray, cv2.CV_64F).var())}


def views_from_frames(frames, board: dict, min_tags: int = 4, apart_px: float = 25.0, limit: int = 40) -> list[dict]:
    """Views of the board from pictures, leaving out those in which the board sits where it sat in a
    view already kept (its tags' mean position within ``apart_px``, and as many tags): a calibration
    wants different views, not many of the same. At most ``limit`` views."""
    return list(_distinct(frames, board, min_tags, apart_px, limit))


def _distinct(frames, board: dict, min_tags: int = 4, apart_px: float = 25.0, limit: int = 40):
    kept: list[dict] = []
    for frame in frames:
        view = find_board(frame, board, min_tags)
        if view is None:
            continue
        centre = view["image_px"].mean(axis=0)
        spread = float(view["image_px"].std())
        if any(np.linalg.norm(centre - k["_centre"]) < apart_px and abs(spread - k["_spread"]) < apart_px / 4 for k in kept):
            continue
        view["_centre"], view["_spread"] = centre, spread
        kept.append(view)
        yield view
        if len(kept) >= limit:
            return


def views_from_video(video, board: dict, every: int = 5, **options) -> list[dict]:
    """Views of the board from a recording (every ``every``-th frame is looked at)."""
    cv2 = _cv2()
    cap = cv2.VideoCapture(str(video))

    def frames():
        k = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                return
            if k % every == 0:
                yield frame
            k += 1

    try:
        return views_from_frames(frames(), board, **options)
    finally:
        cap.release()


def capture_views(index: int, board: dict, seconds: float = 40.0, settings: dict | None = None, progress=None, **options):
    """Views of the board straight from a camera: open it with the run's settings (``camera.apply_settings``:
    the same picture size, exposure and focus as in a run), and for ``seconds`` keep every picture in which
    the board sits somewhere new. Move the board slowly through the whole picture meanwhile: near and far,
    tilted, into every corner. Returns (views, (width, height)). ``progress(kept)`` is called when a view is kept."""
    import time

    from .camera import apply_settings

    cv2 = _cv2()
    cap = cv2.VideoCapture(index)
    size = None
    try:
        apply_settings(cap, settings)
        end = time.monotonic() + seconds

        def frames():
            nonlocal size
            while time.monotonic() < end:
                ok, frame = cap.read()
                if not ok:
                    raise IOError(f"camera {index} gave no frame")
                size = (frame.shape[1], frame.shape[0])
                yield frame

        kept = []
        for view in _distinct(frames(), board, **options):
            kept.append(view)
            if progress:
                progress(len(kept))
        return kept, size
    finally:
        cap.release()


# ---- the calibration ------------------------------------------------------------------------------------

def _fit(views: list[dict], size: tuple[int, int], model: str):
    cv2 = _cv2()
    obj = [v["object_mm"].astype(np.float32).reshape(-1, 1, 3) for v in views]
    img = [v["image_px"].astype(np.float32).reshape(-1, 1, 2) for v in views]
    if model == "fisheye":
        def flag(name):                           # OpenCV 4 keeps these under cv2.fisheye, OpenCV 5 under cv2
            return getattr(cv2.fisheye, name, None) or getattr(cv2, name)

        obj = [o.astype(np.float64).reshape(1, -1, 3) for o in obj]
        img = [i.astype(np.float64).reshape(1, -1, 2) for i in img]
        rms, k, d, rvecs, tvecs = cv2.fisheye.calibrate(obj, img, size, np.eye(3), np.zeros((4, 1)),
                                                        flags=flag("CALIB_RECOMPUTE_EXTRINSIC") | flag("CALIB_FIX_SKEW"),
                                                        criteria=(cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 200, 1e-7))
    else:
        flags = cv2.CALIB_RATIONAL_MODEL if model == "rational" else 0
        rms, k, d, rvecs, tvecs = cv2.calibrateCamera(obj, img, size, None, None, flags=flags)
    terms = {"fisheye": 4, "pinhole": 5, "rational": 8}[model]
    return float(rms), k, np.asarray(d, dtype=np.float64).ravel()[:terms], rvecs, tvecs


def coverage(views: list[dict], size: tuple[int, int], grid=(8, 6)) -> float:
    """Share of the picture, cut into ``grid`` cells, in which at least one board corner was seen."""
    seen = np.zeros((grid[1], grid[0]), dtype=bool)
    for v in views:
        col = np.clip((v["image_px"][:, 0] / size[0] * grid[0]).astype(int), 0, grid[0] - 1)
        row = np.clip((v["image_px"][:, 1] / size[1] * grid[1]).astype(int), 0, grid[1] - 1)
        seen[row, col] = True
    return float(seen.mean())


def calibrate(views: list[dict], size: tuple[int, int], model: str = "auto") -> dict:
    """Fit a lens model to views of the board (``views_from_frames``). ``size`` is the picture's
    (width, height) in pixels. Returns the lens as a dict:

    ``model``, ``size``, ``fx``, ``fy`` (focal lengths in pixels), ``cx``, ``cy`` (the picture's centre),
    ``dist`` (the model's distortion terms), ``rms_px`` (how far the board's corners lie from where the
    model puts them), ``views``, ``points``, ``coverage``, ``fov_deg`` (horizontal, vertical),
    ``per_view_rms_px`` and ``tried`` (the error of every model that could be fitted).
    """
    if len(views) < 3:
        raise ValueError("a lens calibration needs at least three views of the board; ten or more different ones are better")
    size = (int(size[0]), int(size[1]))
    fits = {}
    for name in (MODELS if model == "auto" else (model,)):
        try:
            fits[name] = _fit(views, size, name)
        except Exception as exc:                      # the fisheye fit refuses views it finds ill-conditioned
            if model != "auto":
                raise ValueError(f"the {name} model could not be fitted to these views: {exc}") from exc
    fits = {n: f for n, f in fits.items() if np.isfinite(f[0])}
    if not fits:
        raise ValueError("no lens model could be fitted to these views")
    best = min(f[0] for f in fits.values())
    chosen = next(n for n in MODELS if n in fits and fits[n][0] <= MODEL_MARGIN * best)
    rms, k, d, rvecs, tvecs = fits[chosen]
    lens = {"model": chosen, "size": list(size), "fx": float(k[0, 0]), "fy": float(k[1, 1]), "cx": float(k[0, 2]),
            "cy": float(k[1, 2]), "dist": [float(v) for v in d], "rms_px": rms, "views": len(views),
            "points": int(sum(len(v["image_px"]) for v in views)), "coverage": coverage(views, size),
            "tried": {n: round(f[0], 4) for n, f in fits.items()}}
    per_view = []
    for v, rvec, tvec in zip(views, rvecs, tvecs):
        again = project(lens, v["object_mm"], rvec, tvec)
        per_view.append(float(np.sqrt(np.mean(np.sum((again - v["image_px"]) ** 2, axis=1)))))
    lens["per_view_rms_px"] = [round(v, 4) for v in per_view]
    lens["fov_deg"] = [round(v, 2) for v in field_of_view(lens)]
    return lens


def judge(lens: dict, limits: dict | None = None) -> list[str]:
    """What is weak about a calibration, in plain words; an empty list when nothing is."""
    lim = {**LIMITS, **(limits or {})}
    problems = []
    if lens["views"] < lim["views_min"]:
        problems.append(f"{lens['views']} views: use {lim['views_min']} or more, from different sides and distances")
    if lens["coverage"] < lim["coverage_min"]:
        problems.append(f"the board's corners were seen in {100 * lens['coverage']:.0f} % of the picture: show it in the "
                        f"corners and along the edges too, where the lens bends most")
    if lens["rms_px"] > lim["rms_px_max"]:
        worst = int(np.argmax(lens.get("per_view_rms_px") or [0]))
        problems.append(f"corners lie {lens['rms_px']:.2f} px from the model: a blurred or bent board, or a moving one "
                        f"(view {worst} is the worst)")
    return problems


def to_config(cfg: dict, camera_id: str, lens: dict, date: str, basis: str | None = None) -> dict:
    """A copy of the configuration with the lens stored under the camera's ``calibration``."""
    import copy

    new = copy.deepcopy(cfg)
    keep = {k: lens[k] for k in ("model", "size", "fx", "fy", "cx", "cy", "dist", "rms_px", "views", "coverage", "fov_deg")}
    cal = new["devices"][camera_id].setdefault("calibration", {})
    cal["lens"] = {**keep, "date": date}
    cal["basis"] = basis or f"lens: tag board, {lens['views']} views, {date}"
    return new


def lens_of(cfg: dict | None, camera_id: str, size=None) -> dict | None:
    """The lens stored for a camera, or None. With ``size`` (width, height) also None when the lens was
    calibrated at another picture size: its numbers do not carry over."""
    lens = (((cfg or {}).get("devices", {}).get(camera_id) or {}).get("calibration") or {}).get("lens")
    if not lens or (size is not None and None not in tuple(size) and list(lens.get("size", [])) != [int(size[0]), int(size[1])]):
        return None
    return lens


# ---- using a lens ---------------------------------------------------------------------------------------

def _k(lens: dict) -> np.ndarray:
    return np.array([[lens["fx"], 0, lens["cx"]], [0, lens["fy"], lens["cy"]], [0, 0, 1]], dtype=np.float64)


def project(lens: dict, points_mm, rvec, tvec) -> np.ndarray:
    """Where the lens puts points (N x 3, in an object's own axes) for the object's pose ``rvec``, ``tvec``
    (OpenCV's rotation vector and translation, camera axes: x right, y down, z away). N x 2 pixels."""
    cv2 = _cv2()
    pts = np.asarray(points_mm, dtype=np.float64).reshape(-1, 1, 3)
    rvec, tvec = np.asarray(rvec, dtype=np.float64).reshape(3, 1), np.asarray(tvec, dtype=np.float64).reshape(3, 1)
    dist = np.asarray(lens["dist"], dtype=np.float64)
    if lens["model"] == "fisheye":
        out, _ = cv2.fisheye.projectPoints(pts, rvec, tvec, _k(lens), dist.reshape(4, 1))
    else:
        out, _ = cv2.projectPoints(pts, rvec, tvec, _k(lens), dist)
    return out.reshape(-1, 2)


def directions(lens: dict, points_px) -> np.ndarray:
    """Pixels to viewing directions: N x 2 of (x / z, y / z) in camera axes, the distortion taken out."""
    cv2 = _cv2()
    pts = np.asarray(points_px, dtype=np.float64).reshape(-1, 1, 2)
    dist = np.asarray(lens["dist"], dtype=np.float64)
    if lens["model"] == "fisheye":
        out = cv2.fisheye.undistortPoints(pts, _k(lens), dist.reshape(4, 1))
    else:
        out = cv2.undistortPoints(pts, _k(lens), dist)
    return out.reshape(-1, 2)


def straighten(lens: dict, points_px) -> np.ndarray:
    """Pixels as a lens without distortion (same focal length and centre) would have shown them: straight
    lines are straight again. N x 2."""
    d = directions(lens, points_px)
    return np.stack([d[:, 0] * lens["fx"] + lens["cx"], d[:, 1] * lens["fy"] + lens["cy"]], axis=1)


def field_of_view(lens: dict) -> tuple[float, float]:
    """Horizontal and vertical angle of view in degrees, between the middles of opposite edges."""
    w, h = lens["size"]
    d = directions(lens, [[0, lens["cy"]], [w - 1, lens["cy"]], [lens["cx"], 0], [lens["cx"], h - 1]])
    return (float(np.degrees(np.arctan(d[1, 0]) - np.arctan(d[0, 0]))), float(np.degrees(np.arctan(d[3, 1]) - np.arctan(d[2, 1]))))


def tag_pose(lens: dict, corners_px, size_mm: float) -> tuple[np.ndarray, np.ndarray] | None:
    """Where a square tag of known size is, from its four corners in the picture (top left, top right,
    bottom right, bottom left): its centre in millimetres in camera axes (x right, y down, z away from
    the camera) and its rotation matrix (the tag's own axes: x to its right, y to its top, z out of its
    face). The distance is the least certain part: a corner off by a tenth of a pixel moves it by about
    distance x 0.1 / (side in pixels). None when no pose fits."""
    cv2 = _cv2()
    s = float(size_mm) / 2.0
    square = np.array([[-s, s, 0], [s, s, 0], [s, -s, 0], [-s, -s, 0]], dtype=np.float64)
    seen = directions(lens, corners_px).reshape(4, 1, 2)
    try:
        n, rvecs, tvecs, errors = cv2.solvePnPGeneric(square, seen, np.eye(3), None, flags=cv2.SOLVEPNP_IPPE_SQUARE)
    except cv2.error:
        return None
    if not n:
        return None
    best = int(np.argmin(np.asarray(errors).ravel())) if errors is not None and len(errors) else 0
    rotation, _ = cv2.Rodrigues(rvecs[best])
    return np.asarray(tvecs[best], dtype=np.float64).ravel(), rotation


_RAYS: dict = {}


def practice_lens(size=(1280, 720)) -> dict:
    """A made-up wide lens (about 120 degrees across, equidistant with a little extra bending), for practice
    and tests. Every value is made up."""
    w, h = size
    return {"model": "fisheye", "size": [int(w), int(h)], "fx": 600.0 * w / 1280, "fy": 598.0 * w / 1280, "cx": 0.51 * w,
            "cy": 0.48 * h, "dist": [-0.02, 0.004, 0.0, 0.0]}


def practice_views(board: dict, lens: dict, count: int = 14, seed: int = 0) -> list[np.ndarray]:
    """Pictures of the board held in front of a camera with the given lens at ``count`` made-up poses:
    near and far, tilted, and pushed towards the corners of the picture."""
    cv2 = _cv2()
    rng = np.random.default_rng(seed)
    w_mm, h_mm = board_size_mm(board)
    frames = []
    for k in range(count):
        tilt = np.radians(rng.uniform(-35, 35, 2))
        rvec, _ = cv2.Rodrigues(cv2.Rodrigues(np.array([tilt[0], 0, 0]))[0] @ cv2.Rodrigues(np.array([0, tilt[1], np.radians(rng.uniform(-20, 20))]))[0])
        distance = rng.uniform(130, 330)
        aim = np.array([rng.uniform(-0.75, 0.75), rng.uniform(-0.55, 0.55)]) * distance     # where the board's middle sits
        rotation = cv2.Rodrigues(rvec)[0]
        tvec = np.array([aim[0], aim[1], distance]) - rotation @ np.array([w_mm / 2, h_mm / 2, 0])
        frames.append(render_view(board, lens, rvec, tvec))
    return frames


def render_view(board: dict, lens: dict, rvec, tvec, px_per_mm: float = 8.0, background: int = 110) -> np.ndarray:
    """A picture of the board as a camera with this lens would take it, for the board's pose ``rvec``,
    ``tvec`` (millimetres; the board's axes: x right, y down, origin at its first tag's top left corner).
    For practice and for tests: the lens that made the picture is known."""
    cv2 = _cv2()
    w, h = lens["size"]
    sheet = board_image(board, px_per_mm)
    margin = board["gap_mm"]
    rotation, _ = cv2.Rodrigues(np.asarray(rvec, dtype=np.float64).reshape(3, 1))
    t = np.asarray(tvec, dtype=np.float64).reshape(3)
    # from a point on the board (mm) to its viewing direction: a homography, then back for every pixel
    plane_to_view = np.column_stack([rotation[:, 0], rotation[:, 1], t])
    view_to_plane = np.linalg.inv(plane_to_view)
    key = (lens["model"], w, h, lens["fx"], lens["fy"], lens["cx"], lens["cy"], tuple(lens["dist"]))
    if _RAYS.get("key") != key:               # every pixel's viewing direction: the same for all views of one lens
        u, v = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
        _RAYS.update(key=key, rays=directions(lens, np.stack([u.ravel(), v.ravel()], axis=1)))
    rays = _RAYS["rays"]
    on_plane = (view_to_plane @ np.column_stack([rays, np.ones(len(rays))]).T).T
    depth = on_plane[:, 2]
    x_mm, y_mm = on_plane[:, 0] / depth, on_plane[:, 1] / depth
    front = depth > 0          # the board's plane in front of the camera along this ray
    map_x = np.where(front, (x_mm + margin) * px_per_mm, -1).reshape(h, w).astype(np.float32)
    map_y = np.where(front, (y_mm + margin) * px_per_mm, -1).reshape(h, w).astype(np.float32)
    return cv2.remap(sheet, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=int(background))
