"""Refuse PDFs that are visibly filled in, before any byte leaves the server (review finding 23).

Catches what a PDF records as entries: typed form-field values, and text, ink or stamps added
in a PDF reader. ponytail: it cannot see handwriting on a scan or text printed into the page
itself; the uploader's blank-form declaration (logged by the view) covers those.
"""

from io import BytesIO

from pypdf import PdfReader

# What a reader adds when someone fills a non-fillable form on screen.
ENTRY_ANNOTATIONS = {"/FreeText", "/Ink", "/Stamp"}
# Values an untouched field reports.
EMPTY_VALUES = {"", "/Off"}

FILLED_FIELDS = "This PDF has filled-in form fields. Upload the blank form."
ADDED_ENTRIES = (
    "This PDF has text or drawing added in a PDF reader. Upload the blank form."
)
UNREADABLE = (
    "This PDF could not be checked for patient data (it is protected or damaged). "
    "Upload an unprotected blank form."
)


def filled_in_reason(pdf: bytes) -> str | None:
    """A message saying why the PDF looks filled in, or None if nothing was found."""
    try:
        reader = PdfReader(BytesIO(pdf))
        if reader.is_encrypted:
            return UNREADABLE
        for field in (reader.get_fields() or {}).values():
            value = field.get("/V")
            if value is not None and str(value).strip() not in EMPTY_VALUES:
                return FILLED_FIELDS
        for page in reader.pages:
            for annotation in page.get("/Annots") or []:
                if annotation.get_object().get("/Subtype") in ENTRY_ANNOTATIONS:
                    return ADDED_ENTRIES
    except Exception:
        # Fail closed: a PDF we cannot inspect is not sent out.
        return UNREADABLE
    return None
