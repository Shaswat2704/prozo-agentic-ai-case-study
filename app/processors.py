from pathlib import Path
import re, math, logging
import pandas as pd
import pymupdf as fitz
from PIL import Image, ImageOps, ImageChops, ImageEnhance, ImageStat
from rapidfuzz import fuzz
from .parcels import frame_flag
try:
    import pytesseract
except Exception:
    pytesseract = None
try:
    import zxingcpp
except ImportError:
    zxingcpp = None



log = logging.getLogger("prozo")


class InputError(ValueError):
    """A problem with the user's files, with a message that is safe to show."""


def safe_cell(value):
    """Stop spreadsheet programs from running user text as a formula."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def _clean(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()

def _capture(pattern, text):
    m = re.search(pattern, text, re.I | re.M)
    return _clean(m.group(1)) if m else ""



AWB_RE = re.compile(
    r"\b(?:AWB|WAYBILL|TRACKING|SHIPMENT[\s_-]*ID)"
    r"(?:[\s_-]*(?:NUMBER|NO\b\.?|ID\b))?"
    r"\s*[:#_\-]?\s*"
    r"([A-Z]{0,4}\d{8,20}[A-Z]{0,3})(?![A-Z0-9])",
    re.I,
)
WEIGHT_RE = re.compile(
    r"\b(?:WEIGHT|WT)\b\.?\s*(?:\(\s*(?:KGS?|GMS?|GRAMS?|G)\s*\))?\s*[:\-]?\s*"
    r"([0-9]+(?:\.[0-9]+)?\s*(?:KGS?|GMS?|GRAMS?|G))\b",
    re.I,
)
NUMBER = r"[0-9]+(?:\.[0-9]+)?"
COMBINED_DIMS_RE = re.compile(
    rf"\bDIMENSIONS?\s*[:\-]?\s*({NUMBER}\s*[x×*]\s*{NUMBER}\s*[x×*]\s*{NUMBER}\s*(?:CM|MM|IN)?)",
    re.I,
)
SIDE_RE = re.compile(
    rf"\b(LENGTH|WIDTH|HEIGHT)\s*(?:\(\s*(CM|MM|IN)\s*\))?\s*[:\-]?\s*({NUMBER})\s*(CM|MM|IN)?\b",
    re.I,
)


def _separate_dims(text):
    """Build L x W x H only when all sides share one unit, or none has a unit."""
    sides = {}
    for line in text.splitlines():
        for label, unit_in_label, value, unit in SIDE_RE.findall(_clean(line)):
            sides[label.upper()] = (value, (unit or unit_in_label).lower())
    if len(sides) < 3:
        return ""
    ordered = [sides[k] for k in ("LENGTH", "WIDTH", "HEIGHT")]
    units = {unit for _, unit in ordered}
    if len(units) != 1:
        return ""
    unit = units.pop()
    return " x ".join(value for value, _ in ordered) + (f" {unit}" if unit else "")


def _candidates(text):
    """Return every AWB, weight and dimension value found in one OCR pass."""
    dims = [_clean(m) for m in COMBINED_DIMS_RE.findall(text)]
    if not dims and _separate_dims(text):
        dims = [_separate_dims(text)]
    return {
        "awb": [m.upper() for m in AWB_RE.findall(text)],
        "weight": [_clean(m) for m in WEIGHT_RE.findall(text)],
        "dimensions": dims,
    }


def _same_value_key(value):
    key = re.sub(r"\s+", "", value.lower()).replace("×", "x").replace("*", "x")
    return re.sub(r"kgs\b", "kg", re.sub(r"(?:gms|gm|grams|gram)\b", "g", key))


def _resolve(passes):
    """Keep a field only when all passes that found it agree on a single value."""
    values, conflicts = {}, {}
    for field in ("awb", "weight", "dimensions"):
        seen = {}
        for found in passes.values():
            for value in found[field]:
                seen.setdefault(_same_value_key(value), value)
        values[field] = next(iter(seen.values())) if len(seen) == 1 else ""
        if len(seen) > 1:
            conflicts[field] = list(seen.values())
    return values, conflicts


# Shorter or lettered barcodes are usually order or routing codes, not AWBs.
BARCODE_AWB_RE = re.compile(r"\d{11,20}")


def _barcode_awbs(image):
    """Return the all-digit barcodes long enough to be an AWB."""
    if zxingcpp is None:
        return []
    try:
        found = zxingcpp.read_barcodes(ImageOps.grayscale(image))
    except Exception:
        return []
    return sorted({b.text for b in found if BARCODE_AWB_RE.fullmatch(b.text)})


def _cross_check(values, conflicts, barcodes):
    """Compare the OCR AWB with barcodes. Return True if only a barcode supplied it."""
    if not barcodes:
        return False
    if "awb" in conflicts:
        conflicts["awb"] = sorted(set(conflicts["awb"]) | set(barcodes))
    elif values["awb"]:
        if values["awb"] not in barcodes:
            conflicts["awb"] = [values["awb"], *barcodes]
            values["awb"] = ""
    elif len(barcodes) == 1:
        values["awb"] = barcodes[0]
        return True
    else:
        conflicts["awb"] = barcodes
    return False


def _yellow_overlay(image):
    """Scanning stations stamp data in yellow. Return it as black text on white, or None."""
    red, green, blue = image.convert("RGB").split()
    mask = ImageChops.darker(red.point(lambda v: 255 if v > 150 else 0), green.point(lambda v: 255 if v > 120 else 0))
    mask = ImageChops.darker(mask, blue.point(lambda v: 255 if v < 110 else 0))
    box = mask.getbbox()
    if box is None or mask.histogram()[255] < 500:
        return None
    text = ImageOps.invert(mask.crop(box))
    return ImageOps.expand(text, border=30, fill=255)


def process_one(path):
    name = Path(path).name

    try:
        with Image.open(path) as raw:
            raw.verify()

        with Image.open(path) as raw:
            im = ImageOps.exif_transpose(raw).convert("RGB")
            width, height = im.size

            gray = ImageOps.grayscale(im)
            stats = ImageStat.Stat(gray)
            contrast = stats.stddev[0]

            if width < 500 or height < 300:
                return _row(
                    name,
                    status="REVIEW_REQUIRED",
                    reason="IMAGE_LOW_RESOLUTION",
                    details="Image is too small for reliable label reading."
                )

            if contrast < 12:
                return _row(
                    name,
                    status="REVIEW_REQUIRED",
                    reason="IMAGE_LOW_CONTRAST",
                    details="Image has very low contrast; label may be obscured or blurred."
                )

            if pytesseract is None:
                return _row(
                    name,
                    status="FAILED",
                    reason="OCR_ENGINE_UNAVAILABLE",
                    details="Install Tesseract OCR and restart the application."
                )

            barcodes = _barcode_awbs(im)

            flag = frame_flag(im)
            if flag and not (flag == "NO_PARCEL" and barcodes):
                reasons = {"NO_PARCEL": "No parcel is visible, so no values are taken from this photo.",
                           "MULTIPLE_PARCELS": "More than one parcel is visible, so values cannot be assigned safely."}
                return _row(name, status="REVIEW_REQUIRED", reason=flag, details=reasons[flag])

            if im.width < 1600:
                scale = min(3.0, 1600 / im.width)
                im = im.resize(
                    (int(im.width * scale), int(im.height * scale))
                )

            prep = ImageEnhance.Contrast(
                ImageOps.grayscale(im)
            ).enhance(1.8)

            # Run every pass so that disagreements between them are visible.
            passes = {}
            texts = []
            for psm in (4, 6, 11):
                text = pytesseract.image_to_string(prep, config=f"--psm {psm}")
                texts.append(text)
                passes[psm] = _candidates(text)

            overlay = _yellow_overlay(im)
            if overlay is not None:
                text = pytesseract.image_to_string(overlay, config="--psm 6")
                texts.append(text)
                passes["overlay"] = _candidates(text)

            values, conflicts = _resolve(passes)
            barcode_only = _cross_check(values, conflicts, barcodes)
            awb, weight, dims = values["awb"], values["weight"], values["dimensions"]
            text = "\n".join(texts)

    except Exception:
        log.exception("Could not process %s", name)
        return _row(
            name,
            status="FAILED",
            reason="INVALID_IMAGE",
            details="The image is damaged or could not be processed."
        )

    if not _clean(text) and not (conflicts or barcode_only):
        return _row(
            name,
            status="REVIEW_REQUIRED",
            reason="LABEL_UNREADABLE",
            details="No usable text was detected by OCR."
        )

    if conflicts:
        return _row(
            name,
            status="REVIEW_REQUIRED",
            reason="MULTIPLE_CANDIDATES",
            awb=awb,
            weight=weight,
            dimensions=dims,
            details="Different values found: "
            + "; ".join(f"{k}: {', '.join(v)}" for k, v in conflicts.items())
        )

    if barcode_only:
        return _row(
            name,
            status="REVIEW_REQUIRED",
            reason="BARCODE_ONLY",
            awb=awb,
            weight=weight,
            dimensions=dims,
            details="AWB came from a barcode and was not confirmed by the label text."
        )

    if not any([awb, weight, dims]):
        return _row(
            name,
            status="REVIEW_REQUIRED",
            reason="LABEL_UNREADABLE",
            details="OCR returned text, but no supported shipment fields were confidently identified."
        )

    if not (awb and weight and dims):
        return _row(
            name,
            status="REVIEW_REQUIRED",
            reason="PARTIAL_EXTRACTION",
            awb=awb,
            weight=weight,
            dimensions=dims,
            details="One or more required shipment fields could not be reliably extracted."
        )

    # A conservative confidence proxy, not a calibrated model probability.
    fields = sum(bool(x) for x in [awb, weight, dims])
    confidence = round(min(.95, .55 + .13 * fields), 2)

    return _row(
        name,
        status="COMPLETED",
        reason="FIELDS_EXTRACTED",
        awb=awb,
        weight=weight,
        dimensions=dims,
        confidence=confidence,
        details="Multi-pass Tesseract OCR with conservative label-field patterns; verify before dispatch."
    )

def _row(name, status, reason, awb="", weight="", dimensions="", confidence=0, details=""):
    return {"image_file":name,"tracking_awb":awb,"weight":weight,"dimensions":dimensions,"status":status,"reason_code":reason,"confidence":confidence,"details":details}

def normid(v):
    if pd.isna(v): return ""
    return re.sub(r"[^A-Z0-9]", "", str(v).upper())
NAME_ALIASES = {"MD": "MOHAMMAD", "MOHD": "MOHAMMAD", "MOHAMMED": "MOHAMMAD"}
NAME_REVIEW_SCORE = 75


def normname(v):
    if pd.isna(v):
        return ""
    words = re.findall(r"[A-Z]+", str(v).upper())
    return " ".join(sorted(NAME_ALIASES.get(w, w) for w in words))

def pdftext(path):
    with fitz.open(path) as doc:
        return "\n".join(page.get_text("text", sort=True) for page in doc)

NUMBER_WORD = re.compile(r"\d[\d,]*(?:\.\d+)?")
ID_WORD = {"uan": re.compile(r"\d{12}"), "ip": re.compile(r"\d{10}")}
# Totals printed on the challan, used to prove that no row was missed or misread.
TOTAL_LABEL = {"uan": "Total EPF Contribution", "ip": "Total IP Contribution"}


def _number(word):
    return float(word.replace(",", ""))


def _lines(page):
    """Group the page's words into visual lines, each sorted left to right."""
    lines = []
    for x0, y0, _, _, word, *_ in sorted(page.get_text("words"), key=lambda w: (w[1], w[0])):
        if not lines or y0 - lines[-1][0] > 3:
            lines.append((y0, []))
        lines[-1][1].append((x0, word))
    return [(y, sorted(words)) for y, words in lines]


def _second_name_column(lines):
    """Left edge of the 'Name as per UAN Repository' column, if the PDF has one."""
    for _, words in lines:
        for (x0, word), (_, following) in zip(words, words[1:]):
            if word == "UAN" and following == "Repository":
                return x0 - 2
    return float("inf")


def _pf_values(numbers):
    # Gross, EPF, EPS, EDLI, EE, EPS, ER (difference), NCP days, optional refunds.
    if len(numbers) not in (8, 9):
        return None
    ee, eps, difference = numbers[4:7]
    return ee if abs(ee - eps - difference) <= 1 else None


def _esic_values(numbers):
    # Days, total wages, IP contribution.
    return numbers[2] if len(numbers) == 3 else None


def parse_ecr(path, kind):
    """Read ECR rows by word position. Unreadable rows are kept with amount None."""
    records = []
    with fitz.open(path) as doc:
        split = float("inf")
        for page in doc:
            lines = _lines(page)
            split = min(split, _second_name_column(lines))
            last_y = None
            for y, words in lines:
                at = next((n for n, (_, w) in enumerate(words) if ID_WORD[kind].fullmatch(w)), None)
                if at is None:
                    # A name that wrapped onto the next line.
                    wrapped = last_y is not None and 0 < y - last_y <= 14
                    if wrapped and all(w.isalpha() or w == "." for _, w in words):
                        records[-1]["name"] += "".join(f" {w}" for x, w in words if x < split)
                        last_y = y
                    continue
                rest = words[at + 1:]
                first_number = next((n for n, (_, w) in enumerate(rest) if NUMBER_WORD.fullmatch(w)), len(rest))
                name = " ".join(w for x, w in rest[:first_number] if x < split)
                numbers = [_number(w) for _, w in rest[first_number:] if NUMBER_WORD.fullmatch(w)]
                amount = (_pf_values if kind == "uan" else _esic_values)(numbers)
                record = {"identifier": words[at][1], "name": name, "amount": amount}
                if kind == "ip" and amount is not None:
                    record["wages"] = numbers[1]
                records.append(record)
                last_y = y
    return records


def printed_total(text, kind):
    """Return the challan's own contribution total, or None if it is not printed."""
    if kind == "uan":
        found = re.search(TOTAL_LABEL[kind] + r"\s+([\d,]+)", text)
        return _number(found.group(1)) if found else None
    # ESIC prints the labels on one line and the values on the next, in the same order.
    found = re.search(TOTAL_LABEL[kind] + r"[^\n]*\n\s*([\d,]+(?:\.\d+)?)", text)
    return _number(found.group(1)) if found else None


def completeness_warning(records, text, kind):
    label = "PF" if kind == "uan" else "ESIC"
    unread = sum(r["amount"] is None for r in records)
    if unread:
        return f"{label}: {unread} row(s) could not be read."
    total = printed_total(text, kind)
    if total is None:
        return f"{label}: no printed total found, so completeness was not checked."
    parsed = sum(r["amount"] for r in records)
    if abs(parsed - total) > 1:
        return f"{label}: rows add up to {parsed:.0f} but the challan total is {total:.0f}."
    return ""

def _amount(v):
    if pd.isna(v) or str(v).strip()=="": return None
    try: return round(float(str(v).replace(",", "").replace("₹", "").strip()),2)
    except Exception: return None

def match(identifier,name,expected,records):
    key=normid(identifier)
    if not key: return {"status":"Missing","ecr_name":"","ecr_amount":None,"difference":None,"name_score":None,"reason":"Wagesheet identifier is blank."}
    found=[x for x in records if normid(x["identifier"])==key]
    if not found: return {"status":"Missing","ecr_name":"","ecr_amount":None,"difference":None,"name_score":None,"reason":"Identifier not found in ECR."}
    r=found[0]
    if len(found) > 1 or r["amount"] is None:
        why = (f"Identifier appears {len(found)} times in the ECR." if len(found) > 1
               else "Identifier found, but its ECR row could not be read.")
        return {"status":"Review required","ecr_name":r["name"],"ecr_amount":r["amount"],"difference":None,"name_score":None,"reason":why}
    ours, theirs = normname(name), normname(r["name"])
    score = fuzz.ratio(ours, theirs) if ours and theirs else 0
    if not ours or ours != theirs:
        close = score >= NAME_REVIEW_SCORE
        return {
            "status": "Review required" if close else "Name mismatch",
            "ecr_name": r["name"],
            "ecr_amount": r["amount"],
            "difference": None if expected is None or r["amount"] is None else round(expected - r["amount"], 2),
            "name_score": score,
            "reason": ("Names are close but not identical; please check. " if close else "Names do not match. ")
            + f"Similarity {score:.1f}.",
        }
    if expected is None or r["amount"] is None:
        return {"status":"Review required","ecr_name":r["name"],"ecr_amount":r["amount"],"difference":None,"name_score":score,"reason":"Amount could not be parsed; manual review required."}
    diff=round(expected-r["amount"],2)
    if abs(diff)>1:
        return {"status":"Amount mismatch","ecr_name":r["name"],"ecr_amount":r["amount"],"difference":diff,"name_score":score,"reason":f"Wagesheet amount ₹{expected:.2f}; ECR amount ₹{r['amount']:.2f}; difference ₹{diff:.2f}."}
    return {"status":"Matched","ecr_name":r["name"],"ecr_amount":r["amount"],"difference":diff,"name_score":score,"reason":"Identifier, normalized name and amount matched within ₹1 tolerance."}

def process_ecr_bundle(wage,pf,esic,out):
    df=pd.read_excel(wage, dtype=str); df.columns=[re.sub(r"[^a-z0-9]","",str(c).lower()) for c in df.columns]
    def col(*names):
        for n in names:
            k=re.sub(r"[^a-z0-9]","",n.lower())
            if k in df.columns: return k
        return None
    nc=col("Name"); uc=col("UAN"); ic=col("IP Number"); pc=col("PF @ 12%","PF"); ec=col("ESIC @ 0.75%","ESIC")
    if not all([nc,uc,ic,pc,ec]): raise InputError("Required columns: Name, UAN, IP Number, PF @ 12%, ESIC @ 0.75%.")
    pf_text=pdftext(pf); esic_text=pdftext(esic)
    if len(pf_text.strip()) < 30: raise InputError("PF ECR PDF has no usable text layer. It may be scanned; OCR the PDF before reconciliation.")
    if len(esic_text.strip()) < 30: raise InputError("ESIC ECR PDF has no usable text layer. It may be scanned; OCR the PDF before reconciliation.")
    pf_records=parse_ecr(pf,"uan"); esic_records=parse_ecr(esic,"ip")
    warnings={"PF":completeness_warning(pf_records,pf_text,"uan"),"ESIC":completeness_warning(esic_records,esic_text,"ip")}
    if not pf_records: raise InputError("No 12-digit UAN records were detected in PF ECR. Check the PDF layout or parser rules.")
    if not esic_records: raise InputError("No 10-digit IP Number records were detected in ESIC ECR. Check the PDF layout or parser rules.")
    rows=[]
    for _,r in df.iterrows():
        p=match(r[uc],r[nc],_amount(r[pc]),pf_records); e=match(r[ic],r[nc],_amount(r[ec]),esic_records)
        # If a file was not fully read, an absent identifier is not proof of non-payment.
        for label, verdict in (("PF", p), ("ESIC", e)):
            if verdict["status"] == "Missing" and warnings[label] and "not checked" not in warnings[label]:
                verdict["status"] = "Review required"
                verdict["reason"] = "Not found, but the ECR may be incomplete. " + warnings[label]
        rows.append({"Name":r[nc],"UAN":r[uc],"IP Number":r[ic],"PF Status":p["status"],"PF Reason":p["reason"],"PF ECR Name":p["ecr_name"],"PF Wagesheet Amount":_amount(r[pc]),"PF ECR EE Share":p["ecr_amount"],"PF Difference":p["difference"],"PF Name Similarity":p["name_score"],"ESIC Status":e["status"],"ESIC Reason":e["reason"],"ESIC ECR Name":e["ecr_name"],"ESIC Wagesheet Amount":_amount(r[ec]),"ESIC ECR IP Contribution":e["ecr_amount"],"ESIC Difference":e["difference"],"ESIC Name Similarity":e["name_score"]})
    result=pd.DataFrame(rows)
    statuses=["Matched","Name mismatch","Amount mismatch","Missing","Review required"]
    summary=pd.DataFrame([{"Metric":"Total employees","PF":len(result),"ESIC":len(result)}]+[{"Metric":s,"PF":int((result["PF Status"]==s).sum()),"ESIC":int((result["ESIC Status"]==s).sum())} for s in statuses])
    notes=pd.DataFrame([{"Rule":"Identifier","Value":"Exact normalized UAN (PF) / IP Number (ESIC) match"},{"Rule":"Name normalization","Value":"Uppercase, remove punctuation, sort tokens; known Mohammad aliases; words must be identical"},{"Rule":"Name threshold","Value":"Not identical: 75 or more = Review required, below 75 = Name mismatch"},{"Rule":"Amount tolerance","Value":"₹1.00 inclusive"},{"Rule":"PDF parsing","Value":"Text-layer extraction; scanned PDFs need OCR and are not silently treated as complete"}])
    for label, note in warnings.items():
        notes.loc[len(notes)] = {"Rule": f"{label} completeness check", "Value": note or "Rows add up to the challan total."}
    result=result.map(safe_cell)
    with pd.ExcelWriter(out,engine="openpyxl") as w:
        result.to_excel(w,index=False,sheet_name="Employee Verification"); summary.to_excel(w,index=False,sheet_name="Summary"); notes.to_excel(w,index=False,sheet_name="Matching Rules")
    return {"warnings":" ".join(w for w in warnings.values() if w),"employees":len(result),"pf_records_parsed":len(pf_records),"esic_records_parsed":len(esic_records)}
