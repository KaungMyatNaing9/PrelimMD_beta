"""Put the demo's three patients on file: learn each one's blank form, then read their copy.

    python scripts/seed_demo.py [--api http://127.0.0.1:8000]

The patients are invented ones from the benchmark (data/real-forms/LARGE), chosen because
their name and date of birth read cleanly. The patient accounts in
frontend/src/lib/session.ts point at them, so change both together. Run it once, on an
empty demo store: run twice, it learns each form again and files a second copy per patient.
"""

import argparse
from pathlib import Path

import requests

LARGE = Path(__file__).resolve().parents[1] / "data" / "real-forms" / "LARGE"
# (blank, filled copy, the name the learned form is shown under)
PATIENTS = [
    (
        "sa1s3_patientpop_com__176153.pdf",
        "sa1s3_patientpop_com__176153_FILLED.pdf",
        "New patient registration form",
    ),
    (
        "swankchiro_com__Patient_Form_Updated-converted_new-2.pdf",
        "swankchiro_com__Patient_Form_Updated-converted_new-2_FILLED.pdf",
        "Chiropractic patient form",
    ),
    (
        "smilesbygibsondmd_co__new_patient_form.pdf",
        "smilesbygibsondmd_co__new_patient_form_FILLED.pdf",
        "Dental new patient form",
    ),
]


def upload(api: str, name: str) -> dict:
    with (LARGE / name).open("rb") as f:
        r = requests.post(f"{api}/api/v1/form-analyses", files={"file": (name, f, "application/pdf")}, timeout=300)
    r.raise_for_status()
    return r.json()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    api = parser.parse_args().api
    for blank, filled, title in PATIENTS:
        learned = requests.post(
            f"{api}/api/v1/form-analyses/{upload(api, blank)['analysis_id']}/derive-template",
            params={"blank": "true", "template_name": title},
            timeout=300,
        )
        learned.raise_for_status()
        copy = upload(api, filled)
        print(f"{title}: learned as {learned.json()['template_id']}, copy read through "
              f"{copy['matched_known_template']}")


if __name__ == "__main__":
    main()
