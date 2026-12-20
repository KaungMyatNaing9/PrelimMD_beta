"""A form learned from a photograph, its blank PDF, and refilling a photograph onto that PDF.

The pages here are drawn, not read: a page of words and rules, and a "photograph" of it
made with a known tilt and margin, so where each point of one lands on the other is known
exactly and the alignment can be checked against it.
"""

from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from app.schemas.form_understanding import DetectedFormField, FormAnalysis
from app.schemas.models import (
    BoundingBox,
    FieldType,
    TemplateDefinition,
    TemplateField,
    TemplatePage,
)
from app.services.templates import ALIGN_THRESHOLD, map_box, page_alignment

PAGE_W, PAGE_H = 1224, 1584
PHOTO_W, PHOTO_H = 1500, 2000
# Where the page's corners land in the photograph: shifted, scaled down and tilted.
CORNERS = np.float32([[150, 120], [1330, 180], [1290, 1840], [110, 1790]])


def _page(seed: int) -> np.ndarray:
    """A form-like page: rows of captions with rules under them. Each seed is another form,
    with its own rows and its own wording, not the same rows filled differently."""
    rng = np.random.default_rng(seed)
    page = np.full((PAGE_H, PAGE_W, 3), 255, np.uint8)
    words = list(rng.permutation(
        ["Name", "Date", "Phone", "Address", "City", "State", "Zip", "Insurance", "Email",
         "Employer", "Allergies", "Pharmacy", "Guardian", "Policy", "Group", "Referral"]
    )[:9])
    for y in range(80 + 11 * seed, PAGE_H - 60, 62 + 6 * (seed % 4)):
        x = 60
        while x < PAGE_W - 260:
            text = " ".join(rng.choice(words, 2)) + f" {int(rng.integers(10, 99))}"
            cv2.putText(page, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 2)
            cv2.line(page, (x, y + 18), (x + 330, y + 18), (0, 0, 0), 2)
            x += 380 + int(rng.integers(0, 40))
    return page


def _photograph(page: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The page photographed on a grey table, and the page->photo pixel transform."""
    source = np.float32([[0, 0], [PAGE_W, 0], [PAGE_W, PAGE_H], [0, PAGE_H]])
    to_photo = cv2.getPerspectiveTransform(source, CORNERS)
    photo = cv2.warpPerspective(page, to_photo, (PHOTO_W, PHOTO_H), borderValue=(90, 90, 90))
    return photo, to_photo


def _in_photo(to_photo: np.ndarray, x: float, y: float) -> tuple[float, float]:
    """A page pixel's place in the photograph, as photograph fractions."""
    px, py = cv2.perspectiveTransform(np.float32([[[x, y]]]), to_photo)[0, 0]
    return float(px) / PHOTO_W, float(py) / PHOTO_H


def _photo_box(to_photo, x0, y0, x1, y1) -> BoundingBox:
    """The photograph-fraction box around a page-pixel rectangle."""
    points = [_in_photo(to_photo, x, y) for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return BoundingBox(x=min(xs), y=min(ys), width=max(xs) - min(xs), height=max(ys) - min(ys))


def _centre(box: BoundingBox) -> tuple[float, float]:
    return box.x + box.width / 2, box.y + box.height / 2


class TestPageAlignment:
    def test_a_photographs_framing_is_recovered(self):
        page = _page(1)
        photo, to_photo = _photograph(page)

        transform, score = page_alignment(photo, page)

        assert transform is not None and score >= ALIGN_THRESHOLD
        # A value written on the third row, in the photograph's fractions...
        box = _photo_box(to_photo, 400, 220, 700, 250)
        moved = map_box(transform, box)
        # ...lands where the page has it, to within a few pixels of a letter page.
        cx, cy = _centre(moved)
        assert abs(cx - 550 / PAGE_W) < 0.004 and abs(cy - 235 / PAGE_H) < 0.004

    def test_another_page_does_not_align(self):
        _, score = page_alignment(_photograph(_page(1))[0], _page(2))
        assert score < ALIGN_THRESHOLD

    def test_a_box_off_the_page_is_dropped_and_one_at_its_edge_is_clipped(self):
        shift = np.array([[1, 0, 0.5], [0, 1, 0], [0, 0, 1]], dtype=float)  # half a page right
        assert map_box(shift, BoundingBox(x=0.7, y=0.1, width=0.2, height=0.05)) is None
        edge = map_box(shift, BoundingBox(x=0.4, y=0.1, width=0.15, height=0.05))
        assert edge is not None and edge.x + edge.width <= 1.0


def _field(field_id: str, value: str, box: BoundingBox, **over) -> DetectedFormField:
    base = {
        "field_id": field_id, "page_index": 0, "label_text": "Value", "normalized_label": "value",
        "field_type": FieldType.SHORT_TEXT, "label_bbox": box, "answer_bbox": box,
        "required_confidence": 0.3, "detection_confidence": 0.9, "source": "ocr_layout",
        "canonical_key": None, "mapping_confidence": 0.0, "mapping_reason": "none",
        "raw_value": value, "normalized_value": value, "is_blank": False, "confidence": 0.9,
    }
    return DetectedFormField(**{**base, **over})


def _slot(field_id: str, x0, y0, x1, y1, **over) -> TemplateField:
    return TemplateField(
        field_id=field_id, label=field_id, field_type=FieldType.SHORT_TEXT,
        bbox=BoundingBox(x=x0 / PAGE_W, y=y0 / PAGE_H, width=(x1 - x0) / PAGE_W, height=(y1 - y0) / PAGE_H),
        **over,
    )


class TestRefillingAPhotograph:
    """Two answer rows close together: by its photograph fraction, the first row's value
    sits in the second row's slot. Lined up with the blank, it sits in its own."""

    def _setup(self, tmp_path, monkeypatch, pdf: bool = False):
        from app.services import regeneration

        page = _page(1)
        photo, to_photo = _photograph(page)
        run = tmp_path / "run_1"
        run.mkdir(parents=True)
        cv2.imwrite(str(run / "normalized_color.png"), photo)
        if pdf:
            (run / "source.pdf").write_bytes(b"%PDF-1.4")
        master = tmp_path / "blank_preview.png"
        cv2.imwrite(str(master), page)
        monkeypatch.setattr(regeneration, "canonical_image_path", lambda _id, _i=0: master)
        template = TemplateDefinition(
            template_id="T60", template_name="Intake", version=1, page_count=1,
            pages=[TemplatePage(page_index=0, canonical_width=PAGE_W, canonical_height=PAGE_H, fields=[
                _slot("first_row", 380, 190, 720, 248),
                _slot("second_row", 380, 260, 720, 318),
            ])],
        )
        analysis = FormAnalysis(
            analysis_id="run_1", source_type="scanned_image", pages=[],
            detected_fields=[_field("f1", "Rosa Villanueva", _photo_box(to_photo, 400, 222, 700, 246))],
            form_fingerprint="x", processing_time_ms=1,
        )
        return regeneration, template, analysis, run

    def test_a_photographed_value_lands_in_its_own_slot(self, tmp_path, monkeypatch):
        regeneration, template, analysis, run = self._setup(tmp_path, monkeypatch)

        unaligned = regeneration.values_from_analysis(analysis, template)
        placed, status = regeneration.align_to_master(analysis, template, run)
        aligned = regeneration.values_from_analysis(placed, template)

        assert unaligned.get("first_row") != "Rosa Villanueva", "the setup must show the fault"
        assert status == "yes"
        assert aligned.get("first_row") == "Rosa Villanueva"
        assert "second_row" not in aligned
        assert analysis.detected_fields[0].answer_bbox != placed.detected_fields[0].answer_bbox, (
            "the stored analysis is not changed, only the copy used for placing"
        )

    def test_a_pdf_and_the_copy_a_template_was_learned_from_are_left_alone(self, tmp_path, monkeypatch):
        regeneration, template, analysis, run = self._setup(tmp_path, monkeypatch, pdf=True)
        assert regeneration.align_to_master(analysis, template, run) == (analysis, None)

        regeneration, template, analysis, run = self._setup(tmp_path / "b", monkeypatch)
        template.derived_from = analysis.analysis_id
        assert regeneration.align_to_master(analysis, template, run) == (analysis, None)

    def test_a_photograph_that_cannot_be_lined_up_says_so(self, tmp_path, monkeypatch):
        regeneration, template, analysis, run = self._setup(tmp_path, monkeypatch)
        cv2.imwrite(str(run / "normalized_color.png"), _photograph(_page(2))[0])

        placed, status = regeneration.align_to_master(analysis, template, run)

        assert status == "no"
        assert placed.detected_fields[0].answer_bbox == analysis.detected_fields[0].answer_bbox

    def test_a_value_read_on_the_table_around_the_page_is_dropped(self, tmp_path, monkeypatch):
        regeneration, template, analysis, run = self._setup(tmp_path, monkeypatch)
        table = BoundingBox(x=0.005, y=0.95, width=0.05, height=0.02)  # bottom-left, off the page
        analysis.detected_fields.append(_field("f2", "IKEA", table))

        placed, _ = regeneration.align_to_master(analysis, template, run)

        assert [f.field_id for f in placed.detected_fields] == ["f1"]


class TestReplacingAPhotographsMaster:
    """The blank PDF's pages replace the photograph's, in place; another form is refused."""

    def _setup(self, tmp_path, monkeypatch, pdf_pages, later=(), text=True):
        """A template learned from a photograph of ``_page(1)``, plus one more photographed
        page per seed in ``later``; and an uploaded PDF of ``pdf_pages``."""
        from app.services import template_builder as B

        page = _page(1)
        photo, to_photo = _photograph(page)
        root = tmp_path / "templates"
        folder = root / "T60"
        folder.mkdir(parents=True)
        cv2.imwrite(str(folder / "blank_preview.png"), photo)
        for index, seed in enumerate(later, start=1):
            cv2.imwrite(str(folder / B.preview_name(index)), _photograph(_page(seed))[0])
        taught_box = _photo_box(to_photo, 400, 222, 700, 246)
        old = TemplateDefinition(
            template_id="T60", template_name="Intake", version=1, page_count=1 + len(later),
            derived_from="run_photo", master_source="image",
            pages=[TemplatePage(page_index=0, canonical_width=PHOTO_W, canonical_height=PHOTO_H, fields=[
                TemplateField(field_id="patient.last_name", label="Last Name",
                              field_type=FieldType.SHORT_TEXT, bbox=taught_box, taught=True),
                TemplateField(field_id="photo_guess", label="Photo guess",
                              field_type=FieldType.SHORT_TEXT, bbox=taught_box),
            ])] + [
                TemplatePage(page_index=index, canonical_width=PHOTO_W, canonical_height=PHOTO_H, fields=[])
                for index in range(1, 1 + len(later))
            ],
        )
        (folder / "template.json").write_text(old.model_dump_json())
        run = tmp_path / "upload"
        run.mkdir()
        (run / "source.pdf").write_bytes(b"%PDF-1.4")
        for index, image in enumerate(pdf_pages):
            cv2.imwrite(str(run / ("normalized_color.png" if index == 0 else f"page_{index}.png")), image)

        def learn(image, index, pdf, answers):
            # The PDF's own geometry, standing in for reading its render.
            learned = TemplatePage(page_index=index, canonical_width=PAGE_W, canonical_height=PAGE_H,
                                   fields=[_slot("patient.phone", 380, 400, 720, 440)])
            return learned, cv2.imread(str(image)), 1

        monkeypatch.setattr(B, "DERIVED_ROOT", root)
        monkeypatch.setattr(B, "_learn_page", learn)
        monkeypatch.setattr(B, "words_from_image", lambda *_: [])
        # The PDF's text layer: a real blank has one, a photograph saved as a PDF does not.
        monkeypatch.setattr(B, "_pdf_words", lambda *_: ["Name"] if text else [])
        monkeypatch.setattr(B.registry, "get", lambda _id: old)
        monkeypatch.setattr(B.registry, "load", lambda: None)
        monkeypatch.setattr(B, "canonical_image_path", lambda _id, i=0: folder / B.preview_name(i))
        return B, folder, run, SimpleNamespace(pages=[None] * len(pdf_pages))

    def test_the_matching_page_of_the_pdf_becomes_the_master(self, tmp_path, monkeypatch):
        letter, form = _page(7), _page(1)  # a packet that opens with another page
        B, folder, run, analysis = self._setup(tmp_path, monkeypatch, [letter, form])

        definition, report = B.replace_master("T60", analysis, run / "normalized_color.png")

        assert report["matched_page"] == 1 and report["printing_found"] >= ALIGN_THRESHOLD
        assert definition.master_source == "pdf" and definition.derived_from is None
        assert definition.template_id == "T60" and definition.template_name == "Intake"
        assert definition.version == 2 and definition.page_count == 1
        stored = cv2.imread(str(folder / "blank_preview.png"))
        assert stored.shape[:2] == (PAGE_H, PAGE_W) and (stored == form).all()
        written = TemplateDefinition.model_validate_json((folder / "template.json").read_text())
        assert written == definition

    def test_a_taught_slot_is_carried_to_where_the_blank_has_it(self, tmp_path, monkeypatch):
        B, _, run, analysis = self._setup(tmp_path, monkeypatch, [_page(1)])

        definition, report = B.replace_master("T60", analysis, run / "normalized_color.png")

        assert report["taught_carried"] == 1 and report["taught_not_carried"] == []
        slots = {f.field_id: f for f in definition.pages[0].fields}
        assert set(slots) == {"patient.phone", "patient.last_name"}, (
            "the photograph's inferred slot goes, the reviewer's slot stays"
        )
        cx, cy = _centre(slots["patient.last_name"].bbox)
        assert slots["patient.last_name"].taught
        assert abs(cx - 550 / PAGE_W) < 0.004 and abs(cy - 234 / PAGE_H) < 0.004

    def test_another_forms_pdf_is_refused_and_nothing_changes(self, tmp_path, monkeypatch):
        B, folder, run, analysis = self._setup(tmp_path, monkeypatch, [_page(2)])
        before = (folder / "template.json").read_text()

        with pytest.raises(ValueError, match="does not match"):
            B.replace_master("T60", analysis, run / "normalized_color.png")

        assert (folder / "template.json").read_text() == before

    def test_an_image_is_not_accepted_as_the_blank(self, tmp_path, monkeypatch):
        B, _, run, analysis = self._setup(tmp_path, monkeypatch, [_page(1)])
        (run / "source.pdf").unlink()

        with pytest.raises(ValueError, match="as a PDF"):
            B.replace_master("T60", analysis, run / "normalized_color.png")

    def test_a_photograph_saved_as_a_pdf_is_not_a_blank(self, tmp_path, monkeypatch):
        B, folder, run, analysis = self._setup(tmp_path, monkeypatch, [_page(1)], text=False)
        before = (folder / "template.json").read_text()

        with pytest.raises(ValueError, match="no text"):
            B.replace_master("T60", analysis, run / "normalized_color.png")

        assert (folder / "template.json").read_text() == before

    def test_every_later_page_must_match_too(self, tmp_path, monkeypatch):
        """The first page matching says nothing about the page after it."""
        B, folder, run, analysis = self._setup(tmp_path, monkeypatch, [_page(1), _page(5)], later=[4])
        before = (folder / "template.json").read_text()

        with pytest.raises(ValueError, match="Page 2 of the learned form"):
            B.replace_master("T60", analysis, run / "normalized_color.png")

        assert (folder / "template.json").read_text() == before
        B2, _, run2, analysis2 = self._setup(tmp_path / "ok", monkeypatch, [_page(1), _page(4)], later=[4])
        definition, _ = B2.replace_master("T60", analysis2, run2 / "normalized_color.png")
        assert definition.page_count == 2


class TestNotAPageOfTheForm:
    def test_part_of_the_right_page_is_not_the_page(self):
        """Half the form agrees with the photograph everywhere it prints, and only the
        other way round shows the half that is missing."""
        top = _page(1)
        top[PAGE_H // 2:] = 255
        _, agreement = page_alignment(_photograph(_page(1))[0], top)
        assert agreement < ALIGN_THRESHOLD


class TestChoicesAndPages:
    def _setup(self, tmp_path, monkeypatch):
        from app.services import regeneration

        page = _page(1)
        photo, to_photo = _photograph(page)
        run = tmp_path / "run_1"
        run.mkdir(parents=True)
        cv2.imwrite(str(run / "normalized_color.png"), photo)
        masters = {0: tmp_path / "p0.png", 1: tmp_path / "p1.png"}
        cv2.imwrite(str(masters[0]), _page(7))
        cv2.imwrite(str(masters[1]), page)
        monkeypatch.setattr(regeneration, "canonical_image_path", lambda _id, i=0: masters.get(i, tmp_path / "none.png"))
        template = TemplateDefinition(
            template_id="T60", template_name="Packet", version=1, page_count=2,
            pages=[TemplatePage(page_index=i, canonical_width=PAGE_W, canonical_height=PAGE_H, fields=[])
                   for i in (0, 1)],
        )
        return regeneration, template, run, to_photo

    def test_a_chosen_tick_is_moved_once_and_lands_in_its_box(self, tmp_path, monkeypatch):
        """A box picked from the learned form is stored in the photograph's frame, so lining
        the page up moves it back onto the form instead of a second time off it."""
        regeneration, template, run, _ = self._setup(tmp_path, monkeypatch)
        box = _slot("tick", 600, 900, 616, 916).bbox  # a tick box on the form (page 1 of the packet)
        analysis = FormAnalysis(
            analysis_id="run_1", source_type="scanned_image", pages=[{"template_page": 1}],
            detected_fields=[_field("f1", "Yes", box, field_type=FieldType.MULTIPLE_CHOICE)],
            form_fingerprint="x", processing_time_ms=1,
        )
        stored = regeneration.master_to_page(box, analysis, template, run, 0)
        analysis.detected_fields[0].ticked_boxes = [stored]

        placed, status = regeneration.align_to_master(analysis, template, run)

        assert status == "yes", "page 0 of the photograph is lined up with template page 1"
        (back,) = placed.detected_fields[0].ticked_boxes
        assert abs(_centre(back)[0] - _centre(box)[0]) < 0.003 and abs(_centre(back)[1] - _centre(box)[1]) < 0.003
        assert placed.detected_fields[0].page_index == 1, "drawn on the page it was matched to"

    def test_a_page_the_template_does_not_have_is_not_a_failure(self, tmp_path, monkeypatch):
        regeneration, template, run, to_photo = self._setup(tmp_path, monkeypatch)
        cv2.imwrite(str(run / "page_1.png"), _photograph(_page(1))[0])
        analysis = FormAnalysis(
            analysis_id="run_1", source_type="scanned_image", pages=[{"template_page": 1}, {"template_page": 5}],
            detected_fields=[_field("f1", "A", _photo_box(to_photo, 400, 222, 700, 246)),
                             _field("f2", "B", _photo_box(to_photo, 400, 222, 700, 246), page_index=1)],
            form_fingerprint="x", processing_time_ms=1,
        )

        _, status = regeneration.align_to_master(analysis, template, run)

        assert status == "yes", "a page with no master is not printed, so it cannot be misplaced"


class TestDeletingATemplate:
    def test_stored_forms_let_go_of_a_deleted_template(self, tmp_path, monkeypatch):
        """Its id is given to the next form learned, and a copy still naming it was
        refilled onto that other form."""
        from app import main

        monkeypatch.setattr(main.settings, "artifact_root", tmp_path)
        monkeypatch.setattr("app.services.templates.release", lambda _id: True)
        for run, template in (("run_a", "T60"), ("run_b", "T61")):
            (tmp_path / run).mkdir()
            (tmp_path / run / "analysis.json").write_text(FormAnalysis(
                analysis_id=run, source_type="x", pages=[], detected_fields=[],
                form_fingerprint="x", processing_time_ms=1, matched_known_template=template,
            ).model_dump_json())

        main.release_template("T60")

        read = {run: FormAnalysis.model_validate_json((tmp_path / run / "analysis.json").read_text())
                for run in ("run_a", "run_b")}
        assert read["run_a"].matched_known_template is None
        assert read["run_b"].matched_known_template == "T61"

    def test_a_deleted_upload_still_says_its_template_was_a_photo(self, tmp_path):
        from app.services.templates import master_source

        (tmp_path / ".deleted" / "run_photo").mkdir(parents=True)
        (tmp_path / ".deleted" / "run_photo" / "source.jpg").write_bytes(b"x")
        template = TemplateDefinition(
            template_id="T60", template_name="t", version=1, page_count=1, derived_from="run_photo",
            pages=[TemplatePage(page_index=0, canonical_width=10, canonical_height=10, fields=[])],
        )
        assert master_source(template, tmp_path) == "image"


class TestLearningRecordsItsSource:
    @pytest.mark.parametrize(("upload", "expected"), [("source.pdf", "pdf"), ("source.jpg", "image")])
    def test_a_template_says_what_its_master_was_made_from(self, tmp_path, monkeypatch, upload, expected):
        from app.services import template_builder as B

        run = tmp_path / "run_1"
        run.mkdir()
        (run / upload).write_bytes(b"x")
        cv2.imwrite(str(run / "normalized_color.png"), _page(1))
        monkeypatch.setattr(B, "DERIVED_ROOT", tmp_path / "templates")
        monkeypatch.setattr(B, "next_template_id", lambda: "T60")
        monkeypatch.setattr(B.registry, "load", lambda: None)
        monkeypatch.setattr(B, "_learn_page", lambda image, index, pdf, answers: (
            TemplatePage(page_index=index, canonical_width=PAGE_W, canonical_height=PAGE_H,
                         fields=[_slot("patient.phone", 380, 400, 720, 440)]),
            cv2.imread(str(image)), 1))
        analysis = FormAnalysis(analysis_id="run_1", source_type="x", pages=[{}], detected_fields=[],
                                form_fingerprint="x", processing_time_ms=1)

        assert B.derive_template(analysis, run / "normalized_color.png").master_source == expected


class TestPrintingNeedsACleanMaster:
    def _template(self, **over) -> TemplateDefinition:
        return TemplateDefinition(
            template_id="T60", template_name="Intake", version=1, page_count=1,
            pages=[TemplatePage(page_index=0, canonical_width=10, canonical_height=10, fields=[])],
            **over,
        )

    def test_a_photographs_master_is_refused_unless_asked_for(self):
        from fastapi import HTTPException

        from app.main import _printable

        with pytest.raises(HTTPException) as refused:
            _printable(self._template(master_source="image"), allow_image_master=False)
        assert refused.value.status_code == 409
        assert refused.value.detail["code"] == "NEEDS_CLEAN_BLANK"
        assert refused.value.detail["template_id"] == "T60"
        _printable(self._template(master_source="image"), allow_image_master=True)
        _printable(self._template(master_source="pdf"), allow_image_master=False)

    def test_an_older_template_is_judged_by_the_upload_it_was_learned_from(self, tmp_path, monkeypatch):
        from app import main

        monkeypatch.setattr(main.settings, "artifact_root", tmp_path)
        (tmp_path / "run_photo").mkdir()
        (tmp_path / "run_photo" / "source.jpg").write_bytes(b"x")
        (tmp_path / "run_pdf").mkdir()
        (tmp_path / "run_pdf" / "source.pdf").write_bytes(b"x")

        assert main._master_source(self._template(derived_from="run_photo")) == "image"
        assert main._master_source(self._template(derived_from="run_pdf")) == "pdf"
        assert main._master_source(self._template(derived_from="run_gone")) is None
        assert main._master_source(self._template()) is None


class TestLinkingAPhotograph:
    def test_a_photograph_finds_its_forms_clean_template_and_no_other(self, tmp_path, monkeypatch):
        from app.services import templates as T

        def template(template_id: str, source: str) -> TemplateDefinition:
            return TemplateDefinition(
                template_id=template_id, template_name=template_id, version=1, page_count=1,
                pages=[TemplatePage(page_index=0, canonical_width=PAGE_W, canonical_height=PAGE_H, fields=[])],
                master_source=source,
            )

        known = {
            "T60": (template("T60", "pdf"), _page(1)),
            "T61": (template("T61", "pdf"), _page(2)),
            # The same form learned from a photograph: never a target, whatever it scores.
            "T62": (template("T62", "image"), _photograph(_page(1))[0]),
        }
        monkeypatch.setattr(T.registry, "all", lambda: [t for t, _ in known.values()])
        monkeypatch.setattr(T.registry, "alignment_page", lambda tid, _i: T._Page(known[tid][1]))

        found = T.find_clean_template(_photograph(_page(1))[0], tmp_path)

        assert found is not None and found[0].template_id == "T60"
        assert T.find_clean_template(_photograph(_page(3))[0], tmp_path) is None


class TestABentPage:
    """One homography describes a flat page. A curled edge moves the print by a smooth amount
    no homography follows, and the patch correction does."""

    def _curled(self, page: np.ndarray, lift: float) -> tuple[np.ndarray, callable]:
        """``page`` with its right 40% curled down by up to ``lift`` pixels, and where each
        page point lands on it."""
        height, width = page.shape[:2]
        bend = lambda x: lift * np.clip((x / width - 0.6) / 0.4, 0, 1) ** 2
        u, v = np.meshgrid(np.arange(width, dtype=np.float32), np.arange(height, dtype=np.float32))
        curled = cv2.remap(page, u, (v - bend(u)).astype(np.float32), cv2.INTER_LINEAR,
                           borderValue=(255, 255, 255))
        return curled, lambda x, y: (x, y + bend(x))

    def test_a_curled_edge_is_followed(self):
        from app.services.templates import page_map

        page = _page(1)
        curled, lands = self._curled(page, lift=30.0)  # 30 px of 1224: 5.3 mm at the edge
        transform, agreement = page_alignment(curled, page)
        assert transform is not None and agreement >= ALIGN_THRESHOLD
        mapping = page_map(curled, page, transform)
        assert mapping.points is not None, "a bend this size is corrected"
        # Points near the curled edge, where they are on the curled picture.
        xs = np.array([1050.0, 1100.0, 1150.0, 1000.0])
        ys = np.array([300.0, 700.0, 1100.0, 1400.0])
        seen = np.stack(lands(xs, ys), 1)
        truth = np.stack([xs / PAGE_W, ys / PAGE_H], 1)
        flat = cv2.perspectiveTransform((seen / [PAGE_W, PAGE_H]).reshape(-1, 1, 2), transform).reshape(-1, 2)
        fixed = mapping(seen / [PAGE_W, PAGE_H])
        mm = lambda p: np.hypot((p[:, 0] - truth[:, 0]) * 215.9, (p[:, 1] - truth[:, 1]) * 279.4).max()
        # Measured 2026-11-26: 3.7 mm with the flat fit, 1.2 mm corrected.
        assert mm(flat) > 2.0, "the setup must show the fault"
        assert mm(fixed) < 1.5 and mm(fixed) < mm(flat) / 2

    def test_a_flat_page_keeps_the_flat_fit(self):
        from app.services.templates import page_map

        page = _page(1)
        photo, _ = _photograph(page)
        transform, _ = page_alignment(photo, page)
        assert page_map(photo, page, transform).points is None


def test_by_name_alone_a_value_follows_its_name_and_by_default_its_place():
    """Two boxes named alike, and a value read as the patient's phone over the emergency
    contact's box. By default its place decides; ``by_position=False`` follows the name."""
    from app.services.regeneration import values_from_analysis

    template = TemplateDefinition(
        template_id="T60", template_name="Intake", version=1, page_count=1,
        pages=[TemplatePage(page_index=0, canonical_width=PAGE_W, canonical_height=PAGE_H, fields=[
            _slot("patient.phone", 380, 190, 720, 248),
            _slot("emergency.phone", 380, 260, 720, 318),
        ])],
    )
    over_the_other = _slot("emergency.phone", 380, 260, 720, 318).bbox
    analysis = FormAnalysis(
        analysis_id="run_1", source_type="scanned_image", pages=[],
        detected_fields=[_field("f1", "(555) 010-0149", over_the_other, canonical_key="patient.phone",
                                label_text="Phone")],
        form_fingerprint="x", processing_time_ms=1,
    )

    assert values_from_analysis(analysis, template).get("emergency.phone") == "(555) 010-0149"
    by_name = values_from_analysis(analysis, template, by_position=False)
    assert by_name.get("patient.phone") == "(555) 010-0149" and "emergency.phone" not in by_name
