"""What happened to a form, and what happened to a patient across their forms.

Two different questions, and the faculty review asks for both. Per-field history already
exists -- `FieldRevision` files the value a correction replaced, append-only, so a chart
review can tell an extraction error from a patient changing their mind. What it cannot
show is the shape of things: everything that happened to one form in order, or how a
patient's own answers moved between the form they filled in March and the one in
September.

Neither is derived from anything new. The revisions are already on disk; this reads them.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from app.schemas.form_understanding import FormAnalysis

# The keys that identify a person. A form that carries none of them belongs to nobody this
# module can name, and is reported that way rather than guessed at.
NAME_KEYS = ("patient.full_name", "patient.last_name", "patient.first_name")
BIRTH_KEY = "patient.date_of_birth"


def _text(value: Any) -> str:
    return "".join(ch for ch in str(value).lower() if ch.isalnum())


def _values(analysis: FormAnalysis) -> dict[str, Any]:
    """The answered fields of an analysis, keyed canonically.

    Fields the vocabulary could not map are left out: without a canonical key there is no
    way to say that a value on one form is *the same field* as a value on another, and
    comparing them by printed caption is what put a patient's name into a subscriber
    section once already.
    """
    found: dict[str, Any] = {}
    for field in analysis.detected_fields:
        key = field.canonical_key
        if not key or field.normalized_value in (None, "", False):
            continue
        found.setdefault(key, field.normalized_value)
    return found


def patient_key(analysis: FormAnalysis) -> str | None:
    """A stable identifier for whoever this form is about, or None.

    Name plus date of birth, which is what a front desk uses and what the data actually
    contains. It is deliberately not a medical record number: the forms do not carry one,
    and inventing an identity for a form that cannot supply one would let two people merge.

    Returning None is a real answer. A form whose name was never read belongs to an
    unidentified patient, and saying so is better than filing it under a near-miss.
    """
    values = _values(analysis)
    birth = values.get(BIRTH_KEY)
    names = [_text(values[k]) for k in NAME_KEYS if values.get(k)]
    if not names or not birth:
        # A form the patient uploaded themselves is filed under the account that sent it.
        own = analysis.submitted_by or {}
        if own.get("name"):
            return f"{_text(own['name'])}|{_text(own.get('dob', ''))}"
        return None
    return f"{'-'.join(sorted(names))}|{_text(birth)}"


def identity(analysis: FormAnalysis) -> tuple[str | None, str | None]:
    """The patient's name and date of birth as the form gives them, for a person to read.

    ``patient_key`` folds both into an identifier; a front desk wants to see them.
    """
    values = _values(analysis)
    parts = [str(values[k]) for k in ("patient.first_name", "patient.last_name") if values.get(k)]
    name = str(values.get("patient.full_name") or " ".join(parts))
    birth = values.get(BIRTH_KEY)
    own = analysis.submitted_by or {}
    name = name or own.get("name", "")
    birth = birth or own.get("dob") or None
    return (name or None, str(birth) if birth else None)


def _day(written: str) -> tuple[int, int, int] | None:
    """Year, month and day of a written date: ISO, or month first as US forms print it."""
    if m := re.fullmatch(r"\s*(\d{4})\D(\d{1,2})\D(\d{1,2})\s*", written):
        return int(m[1]), int(m[2]), int(m[3])
    if m := re.fullmatch(r"\s*(\d{1,2})\D(\d{1,2})\D(\d{4})\s*", written):
        return int(m[3]), int(m[1]), int(m[2])
    return None


def is_patient(analysis: FormAnalysis, name: str, date_of_birth: str, account: str = "") -> bool:
    """Whether a form is about the person with this name and date of birth.

    Every word of the name given must be on the form, in any order and in any of its name
    fields, so "Rosa Villanueva" finds a first and last name read apart. At least two words,
    so a first name alone finds nobody. The dates must be the same day however each is
    written. This is a lookup, not proof of identity: anyone who knows both can make it.
    """
    asked = set(re.findall(r"[a-z0-9]+", name.lower()))
    if len(asked) < 2:
        return False
    # A form a patient uploaded belongs to the account that sent it, and to no other account
    # however alike the names: two accounts called the same never share uploads.
    own = analysis.submitted_by or {}
    if own:
        return bool(account) and own.get("account") == account
    values = _values(analysis)
    birth = values.get(BIRTH_KEY)
    # A form the clinic read is matched on name and birth date both, never on a name alone.
    if not birth or not date_of_birth:
        return False
    stored, given = _day(str(birth)), _day(date_of_birth)
    same_day = stored == given if stored and given else _text(birth) == _text(date_of_birth)
    words: set[str] = set()
    for key in NAME_KEYS:
        if values.get(key):
            words |= set(re.findall(r"[a-z0-9]+", str(values[key]).lower()))
    return same_day and asked <= words


NAME_PARTS = ("patient.first_name", "patient.middle_name", "patient.last_name")
# Questions about the form or the visit, not about the person: they stay with their form.
NOT_THE_PERSON = ("form.", "consent.", "signature.")
# How `canonical_registry.match` reports a caption that is one of the question's own aliases.
EXACT = ("exact alias", "exact alias (plural)")


def standard_record(theirs: list[tuple[FormAnalysis, datetime]]) -> list[dict[str, Any]]:
    """One answer per standard question across a patient's forms, in the vocabulary's order.

    A form asks for the same thing in many places -- the name at the top of every page, the
    birth date twice -- and different forms word it differently. Filed under one canonical
    key, these are one answer. The newest form's value leads; any other value read for the
    same question is kept beside it, because settling a disagreement is a person's job. First,
    middle and last names make the name when no whole name was read, and stand in for it.
    """
    from app.services.canonical_registry import FIELDS, REGISTRY

    values: dict[str, list[Any]] = {}
    for analysis, _ in reversed(theirs):  # newest first
        # On one form, a caption in the question's own words outranks one the matcher reached
        # by a fragment: "Date of next visit with referring physician" ends in "physician" and
        # was filed beside the form's own "Primary Care Physician", so a date led the record.
        exact = {
            f.canonical_key for f in analysis.detected_fields
            if f.mapping_reason in EXACT and f.normalized_value not in (None, "")
        }
        for field in analysis.detected_fields:
            key, value = field.canonical_key, field.normalized_value
            if key not in REGISTRY or key.startswith(NOT_THE_PERSON):
                continue
            if key in exact and field.mapping_reason not in EXACT:
                continue
            if value in (None, "") or isinstance(value, bool):
                continue
            seen = values.setdefault(key, [])
            if _text(value) not in {_text(v) for v in seen}:
                seen.append(value)
    parts = [values[k][0] for k in NAME_PARTS if k in values]
    if "patient.full_name" not in values and len(parts) >= 2:
        values["patient.full_name"] = [" ".join(str(p) for p in parts)]
    if "patient.full_name" in values:
        for key in NAME_PARTS:
            values.pop(key, None)
    return [
        {
            "key": key,
            "label": REGISTRY[key].display_name,
            "value": str(values[key][0]),
            "also": [str(v) for v in values[key][1:]],
        }
        for key in (str(row[0]) for row in FIELDS)
        if key in values
    ]


class Event(NamedTuple):
    at: datetime
    kind: str
    summary: str
    field_id: str | None = None
    label: str | None = None
    was: Any = None
    now: Any = None
    by: str | None = None


def form_timeline(analysis: FormAnalysis, stored_at: datetime) -> list[Event]:
    """Everything that has happened to one form, oldest first.

    The extraction itself is an event: it is the moment the machine asserted values, and a
    timeline that began at the first human correction would imply the values before it
    came from nowhere.
    """
    events = [
        Event(
            at=stored_at,
            kind="extracted",
            summary=(
                f"Read {len(analysis.detected_fields)} fields, "
                f"{sum(f.needs_review for f in analysis.detected_fields)} flagged for review"
            ),
        )
    ]
    for field in analysis.detected_fields:
        for revision in field.history:
            events.append(
                Event(
                    at=revision.superseded_at,
                    kind="corrected",
                    summary=f"{field.label_text} corrected",
                    field_id=field.field_id,
                    label=field.label_text,
                    was=revision.value,
                    now=field.normalized_value,
                    by=revision.superseded_by,
                )
            )
    for attestation in getattr(analysis, "attestations", []) or []:
        events.append(
            Event(
                at=attestation.signed_at,
                kind="signed-off",
                summary=f"Signed off by {attestation.signed_by}",
                by=attestation.signed_by,
            )
        )
    return sorted(events, key=lambda e: e.at)


class Change(NamedTuple):
    key: str
    was: Any
    now: Any


def diff(earlier: FormAnalysis, later: FormAnalysis) -> list[Change]:
    """How a patient's answers moved between two of their forms.

    Only fields both forms answered are compared. A key present on one form and absent from
    the other says nothing about the patient -- that form may simply not have asked -- and
    reporting it as a change would turn a difference between two *questionnaires* into a
    claim about a person.
    """
    before, after = _values(earlier), _values(later)
    return [
        Change(key=key, was=before[key], now=after[key])
        for key in sorted(before.keys() & after.keys())
        if _text(before[key]) != _text(after[key])
    ]


def read_at(folder: Path) -> datetime:
    """When this form was read, as opposed to when its record was last written.

    ``analysis.json`` is rewritten by every correction and every sign-off, so its mtime is
    the time of the *last* change -- which put the extraction after the corrections that
    followed it on the timeline, an order that cannot happen. The uploaded source is
    written once and never touched again, so it dates the reading.
    """
    for name in ("source.pdf", "source.jpg", "source.png", "source.jpeg"):
        source = folder / name
        if source.is_file():
            return datetime.fromtimestamp(source.stat().st_mtime, tz=UTC)
    return datetime.fromtimestamp((folder / "analysis.json").stat().st_mtime, tz=UTC)


def stored_analyses(root: Path) -> list[tuple[FormAnalysis, datetime]]:
    """Every analysis on disk with the time it was read, oldest first."""
    found: list[tuple[FormAnalysis, datetime]] = []
    if not root.is_dir():
        return found
    for folder in root.iterdir():
        record = folder / "analysis.json"
        if not record.is_file():
            continue
        try:
            analysis = FormAnalysis.model_validate_json(record.read_text())
        except ValueError:
            continue  # a partial or older record must not break the history
        found.append((analysis, read_at(folder)))
    return sorted(found, key=lambda pair: pair[1])
