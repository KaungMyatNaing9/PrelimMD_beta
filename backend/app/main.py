import hashlib
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.schemas.form_understanding import Attestation, FieldRevision, FormAnalysis
from app.schemas.models import FieldType, SlotCorrection
from app.services import audit_store
from app.services.capture import new_run_dir, preprocess, save_upload
from app.services.fhir import to_questionnaire_response
from app.services.form_analyzer import FormAnalyzer
from app.services.regeneration import (
    align_to_master,
    loose_values,
    master_to_page,
    regenerate,
    ticks_from_analysis,
    unplaced,
    values_from_analysis,
)
from app.services.template_builder import derive_template, learn_corrections, replace_master
from app.services.templates import registry

app = FastAPI(title="PrelimMD", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://localhost:3002",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:3002",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
    # The app is another origin: without this the browser hides which values a regenerated
    # copy could not place, and the page always said "Every value found a slot."
    expose_headers=["X-Unplaced-Fields", "X-Template-Id", "X-Aligned"],
)


class Correction(BaseModel):
    value: object
    reviewed: bool = True
    # Who is replacing the value. Recorded against the reading being superseded, because
    # "who last touched this field" is the question a chart review asks first.
    corrected_by: str = "reviewer"


def _readable_pdf(source: Path) -> None:
    """Refuse a file that says it is a PDF but cannot be opened as one (422, not a 500)."""
    from app.services import pdf_backend

    try:
        pdf_backend.page_count(source)
    except Exception as exc:  # every parser failure means the same thing here
        raise HTTPException(
            422, detail={"code": "PDF_UNREADABLE", "message": f"This PDF could not be read ({exc})."}
        ) from exc


def run_dir(run_id: str) -> Path:
    path = settings.artifact_root.resolve() / run_id
    if not path.is_dir():
        raise HTTPException(404, "Run not found")
    return path


@app.get("/api/v1/health")
def health():
    return {
        "status": "ok",
        "schema_version": "1.0",
        "vision_provider": settings.vision_provider,
        # Which reader is live decides every image number this project reports, and there
        # was no way to ask. A benchmark run against a server started with a different
        # engine -- or a stale one -- looks exactly like a real result.
        "ocr_engine": settings.ocr_engine,
        "templates": [t.template_id for t in registry.all()],
        # A silent audit trail is worse than none, because it looks like one.
        "audit": audit_store.status(settings.artifact_root.resolve()),
    }


@app.post("/api/v1/form-analyses", status_code=202)
async def create_form_analysis(
    file: UploadFile | None = File(None),
    files: list[UploadFile] | None = File(None),
    template_id: str | None = Form(None),
):
    """Analyse an uploaded form.

    ``files`` accepts a form photographed a page at a time, which is how a patient with a
    phone sends a two-page packet; ``file`` remains for the single-page and PDF case that
    every existing client uses. A PDF already carries its own pages, so only the first is
    read when both arrive.
    """
    pages = [f for f in (files or []) if f is not None and f.filename] or (
        [file] if file is not None else []
    )
    if not pages:
        raise HTTPException(422, "Upload a file as `file`, or one per page as `files`")
    analysis_id, folder = new_run_dir()
    source, kind = await save_upload(pages[0], folder)
    if kind == "pdf":
        _readable_pdf(source)
    else:
        await run_in_threadpool(preprocess, source, kind, folder)
        for index, extra in enumerate(pages[1:], start=1):
            if index >= settings.max_pdf_pages:
                break
            more, more_kind = await save_upload(extra, folder, index)
            if more_kind == "pdf":
                raise HTTPException(
                    422, "Pages sent together must all be images; send a PDF on its own"
                )
            await run_in_threadpool(preprocess, more, more_kind, folder, index)
    # Off the event loop: reading a page is seconds of OCR, and on the loop it held every
    # other request -- the health check included -- and serialised concurrent uploads.
    analysis = await run_in_threadpool(FormAnalyzer().analyze, analysis_id, folder, template_id)
    (folder / "analysis.json").write_text(analysis.model_dump_json(indent=2))
    from app.services.history import patient_key

    audit_store.record(
        settings.artifact_root.resolve(),
        analysis_id,
        "extracted",
        f"Read {len(analysis.detected_fields)} fields, "
        f"{sum(f.needs_review for f in analysis.detected_fields)} flagged for review",
        patient_key=patient_key(analysis),
    )
    return analysis


@app.get("/api/v1/form-analyses")
def list_form_analyses(limit: int = 50):
    """Stored forms, newest first, for the browser."""
    from app.schemas.form_understanding import FormAnalysis

    root = settings.artifact_root.resolve()
    if not root.is_dir():
        return {"analyses": []}

    stored = []
    for folder in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        record = folder / "analysis.json"
        if not record.is_file():
            continue
        try:
            analysis = FormAnalysis.model_validate_json(record.read_text())
        except ValueError:
            continue  # a partial or older record shouldn't break the listing
        stored.append(
            {
                "analysis_id": analysis.analysis_id,
                "source_type": analysis.source_type,
                "field_count": len(analysis.detected_fields),
                "review_count": sum(f.needs_review for f in analysis.detected_fields),
                "matched_known_template": analysis.matched_known_template,
                "stored_at": datetime.fromtimestamp(record.stat().st_mtime, tz=UTC).isoformat(),
            }
        )
        if len(stored) >= limit:
            break
    return {"analyses": stored}


@app.get("/api/v1/form-analyses/{analysis_id}")
def get_form_analysis(analysis_id: str):
    from app.schemas.form_understanding import FormAnalysis

    return FormAnalysis.model_validate_json((run_dir(analysis_id) / "analysis.json").read_text())


@app.get("/api/v1/form-analyses/{analysis_id}/history")
def form_history(analysis_id: str):
    """Everything that has happened to one form, oldest first.

    Read from the run folder while it exists, because that record carries the detail --
    every field's own revisions -- and the audit store deliberately keeps only the events.
    When the folder is gone the store answers instead: an audit trail that disappeared
    with the cache it was filed in would not have been one. ``durable_events`` says how
    much of what is shown is backed by the store, so a thin trail is visible as thin
    rather than looking complete.
    """
    from app.schemas.form_understanding import FormAnalysis
    from app.services.history import form_timeline, patient_key, read_at

    root = settings.artifact_root.resolve()
    filed = audit_store.events_for(root, analysis_id)
    folder = run_dir(analysis_id)
    record = folder / "analysis.json"
    if not record.is_file():
        if not filed:
            raise HTTPException(404, f"No analysis {analysis_id}")
        return {
            "analysis_id": analysis_id,
            "patient_key": next((e["patient_key"] for e in filed if e["patient_key"]), None),
            "source": "audit-store",
            "durable_events": len(filed),
            "events": [
                {"at": e["at"], "kind": e["kind"], "summary": e["summary"],
                 "field_id": e["field_id"], "label": e["label"], "was": e["was"],
                 "now": e["now"], "by": e["by_whom"]}
                for e in filed
            ],
        }
    analysis = FormAnalysis.model_validate_json(record.read_text())
    stored = read_at(folder)
    return {
        "analysis_id": analysis_id,
        "patient_key": patient_key(analysis),
        "source": "run-folder",
        "durable_events": len(filed),
        "events": [e._asdict() for e in form_timeline(analysis, stored)],
    }


@app.get("/api/v1/patients")
def list_patients():
    """Patients this system can name, and how many forms it holds for each.

    A form whose name or date of birth was never read has no patient key and is counted
    separately as unidentified. That count is worth showing: it is the share of the
    archive that cannot be put in front of the right chart.
    """
    from app.services.history import identity, patient_key, stored_analyses

    people: dict[str, dict] = {}
    unidentified = 0
    for analysis, stored in stored_analyses(settings.artifact_root.resolve()):
        key = patient_key(analysis)
        if key is None:
            unidentified += 1
            continue
        entry = people.setdefault(key, {"patient_key": key, "forms": 0, "first_seen": stored})
        entry["forms"] += 1
        entry["last_seen"] = stored
        # Oldest first, so the name shown is the one on the latest form.
        entry["name"], entry["date_of_birth"] = identity(analysis)
    return {
        "patients": sorted(people.values(), key=lambda p: p["last_seen"], reverse=True),
        "unidentified_forms": unidentified,
    }


@app.get("/api/v1/patients/{patient_key}/history")
def patient_history(patient_key: str):
    """One patient's forms over time, and what changed between consecutive ones.

    Only fields *both* forms answered are compared -- see ``history.diff``. A key one form
    asks for and the other does not is a difference between questionnaires, not a change
    in the patient, and reporting it as one would be a fabrication dressed as an audit.
    """
    from app.services.history import patient_key as key_for
    from app.services.history import stored_analyses

    theirs = [
        (a, when)
        for a, when in stored_analyses(settings.artifact_root.resolve())
        if key_for(a) == patient_key
    ]
    if not theirs:
        raise HTTPException(404, f"No forms for patient {patient_key}")
    return {"patient_key": patient_key, **_patient_record(theirs)}


class Submitter(BaseModel):
    name: str
    dob: str = ""
    account: str = ""


@app.post("/api/v1/form-analyses/{analysis_id}/submitted-by")
def mark_submitted_by(analysis_id: str, who: Submitter):
    """File a form a patient uploaded from their own portal under that patient.

    The page may not carry a name the reader can find (a blank name line, a photo at an
    angle), and the patient is the one person who knows whose form it is.
    """
    folder = run_dir(analysis_id)
    analysis = get_form_analysis(analysis_id)
    analysis.submitted_by = {
        "name": who.name.strip(), "dob": who.dob.strip(), "account": who.account.strip().lower(),
    }
    (folder / "analysis.json").write_text(analysis.model_dump_json(indent=2))
    audit_store.record(
        settings.artifact_root.resolve(), analysis_id, "submitted",
        f"Uploaded by the patient, {who.name.strip()}", by=f"patient: {who.name.strip()}",
    )
    return {"analysis_id": analysis_id, "submitted_by": analysis.submitted_by}


@app.get("/api/v1/patients/find")
def find_patient(name: str, date_of_birth: str = "", account: str = ""):
    """A patient's forms, found by name and date of birth, as a front desk would ask.

    The demo's patient sign-in calls this. Knowing a name and a birthday is not proof of
    being that person, so it is a lookup and not authentication; the sign-in page says so.
    Forms are matched person by person rather than by ``patient_key``, so one patient whose
    name was read whole on one form and in two parts on another is still one patient.
    """
    from app.services.history import is_patient, stored_analyses
    from app.services.history import patient_key as key_for

    theirs = [
        (a, when)
        for a, when in stored_analyses(settings.artifact_root.resolve())
        if is_patient(a, name, date_of_birth, account.strip().lower())
    ]
    if not theirs:
        raise HTTPException(404, "No forms are stored for that name and date of birth.")
    return {"patient_key": key_for(theirs[-1][0]), **_patient_record(theirs)}


def _patient_record(theirs: list) -> dict:
    """One patient's forms, newest first, each with what changed since the one before.

    Only fields *both* forms answered are compared -- see ``history.diff``.
    """
    from app.services.history import diff, identity, standard_record

    forms = []
    for index, (analysis, when) in enumerate(theirs):
        changes = diff(theirs[index - 1][0], analysis) if index else []
        forms.append(
            {
                "analysis_id": analysis.analysis_id,
                "stored_at": when.isoformat(),
                "field_count": len(analysis.detected_fields),
                # Only a sign-off that still matches the values: an edit since then undoes it.
                "signed_off": any(
                    a.covers == _attested_digest(analysis, a.field_ids) for a in analysis.attestations
                ),
                "changed_since_previous": [c._asdict() for c in changes],
            }
        )
    name, birth = identity(theirs[-1][0])
    return {
        "name": name,
        "date_of_birth": birth,
        "standard": standard_record(theirs),
        "forms": list(reversed(forms)),
    }


@app.get("/api/v1/form-analyses/{analysis_id}/pages/{page_index}/image")
def analysis_image(analysis_id: str, page_index: int):
    folder = run_dir(analysis_id)
    page = folder / ("normalized_color.png" if page_index == 0 else f"page_{page_index}.png")
    if not page.exists():
        raise HTTPException(404, f"No image for page {page_index}")
    return FileResponse(page, media_type="image/png")


@app.get("/api/v1/form-analyses/{analysis_id}/pages/{page_index}/overlay")
def analysis_overlay(analysis_id: str, page_index: int):
    analysis = get_form_analysis(analysis_id)
    boxes = "".join(
        f'<rect class="field {"unmapped" if not f.canonical_key else "mapped"}" data-field-id="{f.field_id}" x="{f.answer_bbox.x * 1000}" y="{f.answer_bbox.y * 1000}" width="{f.answer_bbox.width * 1000}" height="{f.answer_bbox.height * 1000}"/>'
        for f in analysis.detected_fields
    )
    return Response(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1000"><style>.field{{fill:none;stroke:#d17200;stroke-width:2}}.mapped{{stroke:#1d9a61}}</style>{boxes}</svg>',
        media_type="image/svg+xml",
    )


@app.get("/api/v1/form-analyses/{analysis_id}/debug")
def analysis_debug(analysis_id: str):
    folder = run_dir(analysis_id)
    return {
        "analysis_id": analysis_id,
        "artifacts": {
            "analysis": f"/api/v1/form-analyses/{analysis_id}",
            "image": f"/api/v1/form-analyses/{analysis_id}/pages/0/image",
            "overlay": f"/api/v1/form-analyses/{analysis_id}/pages/0/overlay",
        },
        "files": [p.name for p in folder.iterdir() if p.is_file()],
    }


@app.patch("/api/v1/form-analyses/{analysis_id}/fields/{field_id}")
def correct_analysis_field(analysis_id: str, field_id: str, correction: Correction):
    folder = run_dir(analysis_id)
    analysis = get_form_analysis(analysis_id)
    for field in analysis.detected_fields:
        if field.field_id == field_id:
            # File what is being replaced before replacing it. A correction that silently
            # overwrote the machine's reading would leave a chart review unable to tell an
            # extraction error from a patient changing their mind.
            field.history.append(
                FieldRevision(
                    value=field.normalized_value,
                    source=field.source,
                    confidence=field.confidence,
                    superseded_at=datetime.now(UTC),
                    superseded_by=correction.corrected_by,
                )
            )
            audit_store.record(
                settings.artifact_root.resolve(),
                analysis_id,
                "corrected",
                f"{field.label_text} corrected",
                field_id=field_id,
                label=field.label_text,
                was=field.normalized_value,
                now=correction.value,
                by=correction.corrected_by,
            )
            field.raw_value = correction.value
            field.normalized_value = correction.value
            field.is_blank = False
            field.confidence = 1
            # A patient's own edit is kept, but stays in front of the clinic until staff check
            # it; a reviewer's correction is the check.
            field.needs_review = not correction.reviewed
            field.source = "manual_correction"
            (folder / "analysis.json").write_text(analysis.model_dump_json(indent=2))
            return field
    raise HTTPException(404, "Field not found")


class Confirmation(BaseModel):
    confirmed_by: str = "reviewer"


@app.post("/api/v1/form-analyses/{analysis_id}/fields/{field_id}/confirm")
def confirm_field(analysis_id: str, field_id: str, who: Confirmation):
    """A reviewer says a flagged answer is right as read: the flag goes, the value stays.

    Not a correction: nothing is replaced, so no revision is filed and a tick read off the page
    is still drawn as its tick on a refilled copy. The audit store records who confirmed it.
    """
    folder = run_dir(analysis_id)
    analysis = get_form_analysis(analysis_id)
    for field in analysis.detected_fields:
        if field.field_id == field_id:
            field.needs_review = False
            (folder / "analysis.json").write_text(analysis.model_dump_json(indent=2))
            audit_store.record(
                settings.artifact_root.resolve(), analysis_id, "confirmed",
                f"{field.label_text} confirmed", field_id=field_id, label=field.label_text,
                now=field.normalized_value, by=who.confirmed_by,
            )
            return field
    raise HTTPException(404, "Field not found")


class Choice(BaseModel):
    option: int
    reviewed: bool = True
    chosen_by: str = "reviewer"


def _choice_questions(analysis) -> list:
    """The tick-box questions of a copy read through a learned form, each with its slot.

    The learned form knows every option's caption and box; the copy's own field for the
    question is the one on the same page with the same caption.
    """
    from app.services.canonical_registry import norm
    from app.services.templates import registry

    chosen = analysis.matched_known_template
    if not chosen or not registry.has(chosen):
        return []
    found = []
    for page in registry.get(chosen).pages:
        for slot in page.fields:
            if not slot.option_boxes or len(slot.options) != len(slot.option_boxes):
                continue
            field = next(
                (
                    f for f in analysis.detected_fields
                    if f.page_index == page.page_index
                    and f.field_type == FieldType.MULTIPLE_CHOICE
                    and norm(f.label_text) == norm(slot.label)
                ),
                None,
            )
            if field is not None:
                found.append((field, slot))
    return found


@app.get("/api/v1/form-analyses/{analysis_id}/choices")
def list_choices(analysis_id: str):
    """The tick-box questions on a form, with the options its learned blank prints."""
    analysis = get_form_analysis(analysis_id)
    return {
        "choices": [
            {"field_id": f.field_id, "question": slot.label, "options": slot.options}
            for f, slot in _choice_questions(analysis)
        ]
    }


@app.post("/api/v1/form-analyses/{analysis_id}/choices/{field_id}")
def choose_option(analysis_id: str, field_id: str, choice: Choice):
    """Answer an unanswered tick-box question by choosing one of its printed options.

    The tick is recorded in that option's own box on the learned form, so a regenerated copy
    draws the X there, as for a tick read off the page. The empty answer it replaces is filed
    like any correction, with who chose. An answered question is changed through the
    correction endpoint instead.
    """
    folder = run_dir(analysis_id)
    analysis = get_form_analysis(analysis_id)
    for field, slot in _choice_questions(analysis):
        if field.field_id != field_id:
            continue
        if field.normalized_value not in (None, ""):
            raise HTTPException(409, "This question already has an answer. Edit it instead.")
        if not 0 <= choice.option < len(slot.options):
            raise HTTPException(422, "No such option on this question.")
        caption = slot.options[choice.option]
        field.history.append(
            FieldRevision(
                value=None,
                source=field.source,
                confidence=field.confidence,
                superseded_at=datetime.now(UTC),
                superseded_by=choice.chosen_by,
            )
        )
        audit_store.record(
            settings.artifact_root.resolve(), analysis_id, "corrected",
            f"{field.label_text}: {caption} chosen", field_id=field_id,
            label=field.label_text, was=None, now=caption, by=choice.chosen_by,
        )
        field.raw_value = field.normalized_value = caption
        # The box is on the learned form; a photographed copy keeps its own page's frame.
        field.ticked_boxes = [
            master_to_page(
                slot.option_boxes[choice.option], analysis,
                registry.get(analysis.matched_known_template), folder, field.page_index,
            )
        ]
        field.is_blank = False
        field.confidence = 1
        field.needs_review = not choice.reviewed
        field.source = "manual_choice"
        (folder / "analysis.json").write_text(analysis.model_dump_json(indent=2))
        return field
    raise HTTPException(404, "No tick-box question with that id on this form.")


class SignOff(BaseModel):
    signed_by: str = "reviewer"
    scope: str = "form"
    # Sign off only part of a form when only part was checked. Empty means everything.
    field_ids: list[str] = Field(default_factory=list)
    note: str | None = None


def _attested_digest(analysis, field_ids: list[str]) -> str:
    """A digest of the values being attested to.

    An attestation has to name *what* was approved, not just that approval happened.
    Hashing the values means a later edit cannot inherit somebody's sign-off: the
    attestation stays on file and simply stops matching what the form now says, which is
    what a chart review needs to see.
    """
    wanted = set(field_ids) if field_ids else None
    material = [
        f"{f.field_id}={f.normalized_value!r}"
        for f in analysis.detected_fields
        if wanted is None or f.field_id in wanted
    ]
    return hashlib.sha256("\n".join(sorted(material)).encode()).hexdigest()[:16]


@app.post("/api/v1/form-analyses/{analysis_id}/sign-off", status_code=201)
def sign_off_analysis(analysis_id: str, signoff: SignOff):
    """Record that a person checked these values and stands behind them."""
    folder = run_dir(analysis_id)
    analysis = get_form_analysis(analysis_id)
    known = {f.field_id for f in analysis.detected_fields}
    unknown = [f for f in signoff.field_ids if f not in known]
    if unknown:
        raise HTTPException(404, f"No such field(s): {', '.join(unknown[:5])}")

    covered = signoff.field_ids or sorted(known)
    # Approving a form while fields are still flagged is a decision, not an error -- a
    # reviewer may well have looked at a low-confidence value and judged it right -- but
    # it is worth handing back so the caller can say so rather than discover it later.
    still_flagged = [
        f.field_id for f in analysis.detected_fields if f.field_id in set(covered) and f.needs_review
    ]
    attestation = Attestation(
        scope=signoff.scope,
        signed_by=signoff.signed_by,
        signed_at=datetime.now(UTC),
        covers=_attested_digest(analysis, signoff.field_ids),
        field_ids=signoff.field_ids,
        note=signoff.note,
    )
    analysis.attestations.append(attestation)
    (folder / "analysis.json").write_text(analysis.model_dump_json(indent=2))
    audit_store.record(
        settings.artifact_root.resolve(),
        analysis_id,
        "signed-off",
        f"Signed off by {attestation.signed_by}",
        at=attestation.signed_at,
        by=attestation.signed_by,
    )
    return {
        "attestation": attestation,
        "fields_covered": len(covered),
        "still_flagged": still_flagged,
    }


@app.get("/api/v1/form-analyses/{analysis_id}/sign-off")
def sign_off_status(analysis_id: str):
    """Whether this form's attestations still describe what it currently says."""
    analysis = get_form_analysis(analysis_id)
    out = []
    for att in analysis.attestations:
        out.append(
            {
                **att.model_dump(),
                # Stale means the values moved after the signature. The signature is not
                # wrong and is not removed; it simply no longer covers this form.
                "still_current": att.covers == _attested_digest(analysis, att.field_ids),
            }
        )
    return {
        "attestations": out,
        "signed": any(a["still_current"] for a in out),
        "fields_needing_review": sum(1 for f in analysis.detected_fields if f.needs_review),
    }


def _master_source(template) -> str | None:
    from app.services.templates import master_source

    return master_source(template, settings.artifact_root.resolve())


def _link_to_clean_template(analysis_id: str, analysis) -> str | None:
    """File a photographed form under the learned form with a clean master it is, if any.

    Four of six real phone photographs did not clear the upload matcher against their own
    form's PDF (2026-11-25). Without this, a photograph of a form the clinic already learned
    from its PDF is learned a second time, from the photograph, and its copy is printed on
    the photograph. Recorded on the analysis, as a match is.
    """
    import cv2

    from app.services.templates import find_clean_template

    folder = run_dir(analysis_id)
    page = cv2.imread(str(folder / "normalized_color.png"))
    if (folder / "source.pdf").is_file() or page is None:
        return None
    found = find_clean_template(page, settings.artifact_root.resolve())
    if found is None:
        return None
    analysis.matched_known_template = found[0].template_id
    (folder / "analysis.json").write_text(analysis.model_dump_json(indent=2))
    return found[0].template_id


def _printable(template, allow_image_master: bool) -> None:
    """Refuse to print a copy on a photograph's master unless the caller asks for one.

    A master learned from a photograph keeps the photograph: its tilt, its shadows and the
    table around the page. It is good enough to recognise and read the form, not to hand a
    patient. The form's blank PDF replaces it (``POST /templates/{id}/blank``).
    """
    if allow_image_master or _master_source(template) != "image":
        return
    raise HTTPException(
        409,
        detail={
            "code": "NEEDS_CLEAN_BLANK",
            "message": (
                "This form was learned from a photo, which is not clean enough to print a "
                "copy on. Upload the empty form as a PDF to get a clean copy."
            ),
            "template_id": template.template_id,
            "template_name": template.template_name,
        },
    )


@app.post("/api/v1/templates/{template_id}/fill")
def fill_template(template_id: str, values: dict[str, object], allow_image_master: bool = False):
    """Fill a blank template with supplied content and return the PDF.

    This is the product's main path: a caller holds a blank form and the content a patient
    gave, and wants the form back looking filled in. Reading a filled form is the other
    direction, and only exists to learn a template when no blank one is available.

    Values are keyed by canonical field, which is how a template names its slots, so the
    same dictionary works whether it came from a portal, a prior record, or an extraction.
    """
    try:
        template = registry.get(template_id)
    except KeyError as exc:
        raise HTTPException(404, f"Unknown template {template_id}") from exc
    _printable(template, allow_image_master)
    try:
        pdf = regenerate(template, values)
    except FileNotFoundError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(
        pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{template_id}-filled.pdf"'},
    )


@app.get("/api/v1/form-analyses/{analysis_id}/fhir")
def analysis_as_fhir(analysis_id: str, questionnaire: str | None = None,
                     subject: str | None = None):
    """The analysis as a FHIR QuestionnaireResponse, the shape other systems can read."""
    return to_questionnaire_response(
        get_form_analysis(analysis_id), questionnaire=questionnaire, subject=subject
    )


@app.post("/api/v1/templates/{template_id}/corrections", status_code=200)
def teach_template(template_id: str, corrections: list[SlotCorrection]):
    """Teach a template where a reviewer says its answers live.

    The blank taught where the form offers space; a reviewer looking at a filled copy says
    where an answer is. Each correction names a caption, a page and a region, and becomes
    (or replaces) that caption's slot, so every later copy of the form is read there.
    """
    try:
        definition = learn_corrections(template_id, corrections)
    except KeyError as exc:
        raise HTTPException(404, f"Unknown template {template_id}") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "template_id": definition.template_id,
        "page_count": definition.page_count,
        "field_count": sum(len(page.fields) for page in definition.pages),
    }


@app.delete("/api/v1/form-analyses/{analysis_id}", status_code=200)
def delete_form_analysis(analysis_id: str):
    """Take a stored form off the list, for a clinic clearing out test uploads.

    The run folder is moved aside into ``.deleted`` rather than erased, and the audit store
    keeps every event it already holds, so a deletion is itself on the record.
    """
    folder = run_dir(analysis_id)
    bin_ = settings.artifact_root.resolve() / ".deleted"
    bin_.mkdir(exist_ok=True)
    folder.rename(bin_ / folder.name)
    audit_store.record(settings.artifact_root.resolve(), analysis_id, "deleted", "Form deleted")
    return {"analysis_id": analysis_id, "deleted": True}


@app.delete("/api/v1/templates/{template_id}", status_code=200)
def release_template(template_id: str):
    """Remove a template that was learned at runtime.

    A registered template is matched against every later upload, so one learned to look at
    -- or one learned badly -- keeps changing what the extractor reads until it is removed.
    Only the derived range can be deleted; the corpus masters are evaluation ground truth.
    """
    from app.services.templates import release

    if not release(template_id):
        raise HTTPException(404, f"No derived template {template_id} to remove")
    # Stored forms read through it no longer have it. Left pointing at the id, they were
    # refilled onto whatever form was learned next under that same id.
    root = settings.artifact_root.resolve()
    for record in root.glob("*/analysis.json"):
        try:
            analysis = FormAnalysis.model_validate_json(record.read_text())
        except ValueError:
            continue  # a partial or older record names no template this can clear
        if analysis.matched_known_template == template_id:
            analysis.matched_known_template = None
            record.write_text(analysis.model_dump_json(indent=2))
    return {"template_id": template_id, "released": True,
            "templates": [t.template_id for t in registry.all()]}


@app.get("/api/v1/templates")
def list_templates():
    """Every form this system has learned, newest first, for the templates page.

    ``copies_read`` counts stored forms read through the template, leaving out the upload it
    was learned from: it is how often learning the form once has paid off.
    """
    from collections import Counter

    from app.services.history import stored_analyses
    from app.services.templates import canonical_image_path

    stored = stored_analyses(settings.artifact_root.resolve())
    read = Counter(a.matched_known_template for a, _ in stored)
    mine: dict[str, set[str]] = {}
    for a, _ in stored:
        if a.matched_known_template:
            mine.setdefault(a.matched_known_template, set()).add(a.analysis_id)
    found = []
    for t in registry.all():
        record = canonical_image_path(t.template_id).parent / "template.json"
        found.append(
            {
                "template_id": t.template_id,
                "template_name": t.template_name,
                "page_count": t.page_count,
                "field_count": sum(len(p.fields) for p in t.pages),
                "taught_count": sum(f.taught for p in t.pages for f in p.fields),
                # A template learned from a filled copy records where answers were lifted.
                "from_blank": not any(p.lifted for p in t.pages),
                # A photograph's master reads copies but does not print them.
                "master_source": _master_source(t),
                # The upload a template was learned from is not counted, while it still
                # points at the template: a photo later filed under a clean form does not.
                "copies_read": read[t.template_id] - (1 if t.derived_from in mine.get(t.template_id, set()) else 0),
                "learned_at": (
                    datetime.fromtimestamp(record.stat().st_mtime, tz=UTC).isoformat()
                    if record.is_file() else None
                ),
            }
        )
    return {"templates": sorted(found, key=lambda t: t["learned_at"] or "", reverse=True)}


@app.get("/api/v1/templates/{template_id}/pages/{page_index}/image")
def template_image(template_id: str, page_index: int):
    """A learned form's blank page: the master every copy is refilled onto."""
    from app.services.templates import canonical_image_path

    if not registry.has(template_id):
        raise HTTPException(404, f"Unknown template {template_id}")
    page = canonical_image_path(template_id, page_index)
    if not page.is_file():
        raise HTTPException(404, f"No page {page_index} for template {template_id}")
    return FileResponse(page, media_type="image/png")


@app.post("/api/v1/form-analyses/{analysis_id}/derive-template", status_code=201)
def derive_template_from_analysis(
    analysis_id: str, template_name: str | None = None, blank: bool = False
):
    """Learn a reusable blank template from a form no registered template matched.

    ``blank=true`` says the upload is a blank form, kept exactly as uploaded for its master;
    otherwise the answers read on it are lifted off the page to make one.

    A photograph of a form already learned from its PDF is filed under that form instead of
    being learned again from the photograph (``linked: true``).
    """
    folder = run_dir(analysis_id)
    analysis = get_form_analysis(analysis_id)
    page_image = folder / "normalized_color.png"
    if not page_image.exists():
        raise HTTPException(422, "No normalized page image for this analysis")
    linked = _link_to_clean_template(analysis_id, analysis)
    if linked:
        known = registry.get(linked)
        return {
            "template_id": known.template_id,
            "template_name": known.template_name,
            "field_count": sum(len(page.fields) for page in known.pages),
            "fields": [f.field_id for page in known.pages for f in page.fields],
            "linked": True,
        }
    try:
        definition = derive_template(analysis, page_image, template_name, blank=blank)
    except ValueError as exc:
        raise HTTPException(
            422, detail={"code": "TEMPLATE_NOT_DERIVABLE", "message": str(exc)}
        ) from exc

    analysis.matched_known_template = definition.template_id
    (folder / "analysis.json").write_text(analysis.model_dump_json(indent=2))
    return {
        "template_id": definition.template_id,
        "template_name": definition.template_name,
        "field_count": sum(len(page.fields) for page in definition.pages),
        "fields": [f.field_id for page in definition.pages for f in page.fields],
        "linked": False,
    }


def _derive_for(analysis_id: str, analysis) -> str:
    """Learn this form's own blank master, persist it, and return its template id."""
    linked = _link_to_clean_template(analysis_id, analysis)
    if linked:
        return linked
    folder = run_dir(analysis_id)
    page_image = folder / "normalized_color.png"
    if not page_image.exists():
        raise HTTPException(
            422,
            detail={
                "code": "NO_TEMPLATE_FOR_REGENERATION",
                "message": (
                    "No known template matched this upload and no page image remains to "
                    "learn one from. Pass ?template_id= to choose a template explicitly."
                ),
            },
        )
    try:
        definition = derive_template(analysis, page_image)
    except ValueError as exc:
        raise HTTPException(
            422, detail={"code": "TEMPLATE_NOT_DERIVABLE", "message": str(exc)}
        ) from exc
    analysis.matched_known_template = definition.template_id
    (folder / "analysis.json").write_text(analysis.model_dump_json(indent=2))
    return definition.template_id


@app.post("/api/v1/templates/{template_id}/blank")
async def upload_clean_blank(template_id: str, file: UploadFile = File(...)):
    """Replace a learned form's master with the form's blank PDF.

    The PDF is checked against the learned form first and refused if it is another form.
    The template keeps its id, so every stored copy already read through it now refills
    onto the clean page. The PDF is read in a scratch folder and only its learned pages are
    kept: a blank is not a patient's form and does not belong on the stored-forms list.
    """
    import tempfile

    if not registry.has(template_id):
        raise HTTPException(404, f"Unknown template {template_id}")
    with tempfile.TemporaryDirectory(prefix="blank-") as scratch:
        folder = Path(scratch)
        source, kind = await save_upload(file, folder)
        if kind != "pdf":
            raise HTTPException(
                422,
                detail={"code": "BLANK_NOT_PDF", "message": "Upload the empty form as a PDF."},
            )
        _readable_pdf(source)
        analysis = await run_in_threadpool(
            FormAnalyzer().analyze, f"blank_{template_id}", folder, None
        )
        try:
            definition, report = await run_in_threadpool(
                replace_master, template_id, analysis, folder / "normalized_color.png"
            )
        except ValueError as exc:
            raise HTTPException(
                422, detail={"code": "BLANK_NOT_ACCEPTED", "message": str(exc)}
            ) from exc
    return {
        "template_id": definition.template_id,
        "template_name": definition.template_name,
        "version": definition.version,
        "page_count": definition.page_count,
        "field_count": sum(len(page.fields) for page in definition.pages),
        **report,
    }


@app.get("/api/v1/form-analyses/{analysis_id}/regenerate")
def regenerate_form(
    analysis_id: str, template_id: str | None = None, allow_image_master: bool = False
):
    """Fill this analysis's stored values onto its blank template, as a PDF.

    A template learned from a photograph is refused (409, ``NEEDS_CLEAN_BLANK``) until its
    blank PDF is uploaded, unless ``allow_image_master`` asks for a copy on the photograph.
    """
    analysis = get_form_analysis(analysis_id)
    chosen = template_id or analysis.matched_known_template
    # A form nobody has seen before has no blank master, and requiring a separate call to
    # learn one meant an unseen form could not be regenerated without a person driving the
    # API. The form itself carries everything the master needs, so derive it here: the
    # values are erased out of the page and what is left is the blank.
    #
    # A form that names a template the registry no longer has takes the same road. An
    # analysis remembers the id it matched when it was read, and that template can be gone
    # -- learned into a folder that was cleared, or by a run pointed at its own registry --
    # and the copy was then refused outright, which is a dead end for a form that carries
    # its own blank. Only an id the *caller* named is an error worth reporting, because
    # nothing else can have meant it.
    if chosen and template_id is None and not registry.has(chosen):
        chosen = None
    # A photograph filed under a form learned from a photograph is refilled onto that form's
    # clean PDF template when one has been learned since.
    if chosen and template_id is None and _master_source(registry.get(chosen)) == "image":
        chosen = _link_to_clean_template(analysis_id, analysis) or chosen
    if not chosen:
        chosen = _derive_for(analysis_id, analysis)
    try:
        template = registry.get(chosen)
    except KeyError as exc:
        raise HTTPException(404, f"Unknown template {chosen}") from exc
    _printable(template, allow_image_master)

    # A photograph is framed differently from the blank it is refilled onto; its positions
    # are carried onto the blank's pages before any value is placed by them.
    placed, aligned = align_to_master(analysis, template, run_dir(analysis_id))
    resolved = values_from_analysis(placed, template)
    # A template learned from this very upload shares its page, so a value no slot took is
    # drawn where it was read rather than left off the copy.
    indices = [page.page_index for page in template.pages]
    loose = (
        {index: loose_values(analysis, template, index) for index in indices}
        if template.derived_from == analysis.analysis_id
        else {}
    )
    ticks = {index: ticks_from_analysis(placed, index) for index in indices}
    try:
        pdf = regenerate(template, resolved, ticks=ticks, loose=loose)
    except FileNotFoundError as exc:
        raise HTTPException(422, str(exc)) from exc

    # A template only carries the fields its form was seen to have, so a value can be read
    # correctly and still have nowhere to go -- a form captioning one region "City/State"
    # leaves a correctly read city unplaceable. Saying which values did not make it turns a
    # silently shorter form into a known one.
    drawn = {key for page in loose.values() for _, _, keys in page for key in keys}
    missing = [key for key in unplaced(template, resolved) if key not in drawn]
    return Response(
        pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{analysis_id}_{chosen}.pdf"',
            "X-Template-Id": chosen,
            # Values read from the form that this template has no slot for. Empty is the
            # normal case; anything listed here is on the original and not on the copy.
            "X-Unplaced-Fields": ",".join(missing),
            # For a photographed form: "yes" when its pages were lined up with the blank,
            # "no" when one could not be, so its values were placed by the photograph's
            # own positions and the copy needs checking. Absent for a PDF.
            **({"X-Aligned": aligned} if aligned else {}),
        },
    )
