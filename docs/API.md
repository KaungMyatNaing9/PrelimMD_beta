# API

All routes start with `/api/v1`. Generated from `backend/app/main.py` on 2026-09-14;
the form-understanding path is the only one.

| Route | Purpose |
| --- | --- |
| `GET /health` | — |
| `GET /form-analyses` | Stored forms, newest first, for the browser. |
| `GET /form-analyses/{analysis_id}` | — |
| `GET /form-analyses/{analysis_id}/history` | Everything that has happened to one form, oldest first. |
| `GET /patients` | Patients this system can name, and how many forms it holds for each. |
| `GET /patients/{patient_key}/history` | One patient's forms over time, and what changed between consecutive ones. |
| `GET /patients/find?name=&date_of_birth=` | One patient's forms, found by name and date of birth. The patient sign-in's lookup, not authentication. With `/patients/{key}/history`, also returns `standard`: one answer per standard question across the patient's forms. |
| `GET /form-analyses/{analysis_id}/choices` | The tick-box questions on a form read through a learned form, with the options its blank prints. |
| `POST /form-analyses/{analysis_id}/choices/{field_id}` | Answer an unanswered tick-box question by option number; the tick is recorded in that option's own box, so a regenerated copy draws the X there. |
| `GET /templates` | Every learned form, newest first: pages, answer regions, learned from a blank or a filled copy, `master_source` (`pdf`, `image`, or `null` when unknown), copies read through it. |
| `GET /templates/{template_id}/pages/{page_index}/image` | A learned form's blank page, the master each copy is refilled onto. |
| `GET /form-analyses/{analysis_id}/pages/{page_index}/image` | — |
| `GET /form-analyses/{analysis_id}/pages/{page_index}/overlay` | — |
| `GET /form-analyses/{analysis_id}/debug` | — |
| `PATCH /form-analyses/{analysis_id}/fields/{field_id}` | — |
| `POST /form-analyses/{analysis_id}/sign-off` | Record that a person checked these values and stands behind them. |
| `GET /form-analyses/{analysis_id}/sign-off` | Whether this form's attestations still describe what it currently says. |
| `POST /templates/{template_id}/fill` | Fill a blank template with supplied content and return the PDF. A template learned from a photo is refused (409 `NEEDS_CLEAN_BLANK`) unless `?allow_image_master=true`. |
| `POST /templates/{template_id}/blank` | Replace a learned form's photo master with the form's blank PDF (multipart `file`). Refused (422 `BLANK_NOT_ACCEPTED`) when the PDF is another form. Keeps the template id, carries reviewer-taught slots across, and reports `matched_page`, `printing_found`, `taught_carried`, `taught_not_carried`. |
| `GET /form-analyses/{analysis_id}/fhir` | The analysis as a FHIR QuestionnaireResponse, the shape other systems can read. |
| `POST /templates/{template_id}/corrections` | Teach a template where a reviewer says its answers live. |
| `DELETE /templates/{template_id}` | Remove a template that was learned at runtime. |
| `POST /form-analyses/{analysis_id}/derive-template` | Learn a reusable blank template from a form no registered template matched. A photo of a form already learned from its PDF is filed under that form instead (`linked: true`). |
| `GET /form-analyses/{analysis_id}/regenerate` | Fill this analysis's stored values onto its blank template, as a PDF. A photo is lined up with the blank first (`X-Aligned: yes` or `no`). A template learned from a photo is refused (409 `NEEDS_CLEAN_BLANK`, with `template_id`) unless `?allow_image_master=true`. |
| `POST /form-analyses` | Analyse an uploaded form. |
