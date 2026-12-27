# Case 2: wagesheet vs PF/ESIC ECR

## Use
Under *ECR compliance*, upload the wagesheet (.xlsx) and both ECR PDFs. View verdicts on screen or download the spreadsheet. Samples are in `test_data/case2/`.

## Matching rules
- **Identifier:** exact UAN (PF) or IP Number (ESIC).
- **Name:** ignores case, punctuation and word order; MD/MOHD/MOHAMMED read as MOHAMMAD. Only identical words are `Matched`. Similarity of 75 or more is `Review required`; below that is `Name mismatch`.
- **Amount:** tolerance ₹1.
- **Completeness:** parsed contributions are compared with the total printed on each challan. If they differ, an absent employee is reported for review, not `Missing`.

PDF rows are read by word position. For PF, EE must equal EPS + ER.

## Result on the sample (`sample_outputs/case2_results.xlsx`)

| 12 employees | PF | ESIC |
|---|---|---|
| Matched | 9 | 8 |
| Name mismatch | 1 | 0 |
| Amount mismatch | 1 | 1 |
| Missing | 1 | 2 |
| Review required | 0 | 1 |

## Known limitations
- Verified against one sample of each ECR layout; no real multi-page file tested.
- Scanned (image-only) PDFs are not supported.
- Legacy `.xls` wagesheets are not accepted.
- Strict name rules send harmless spelling variants (Pooja/Puja) to review.

## With more time
Header-driven column mapping, more ECR layouts, OCR for scans.
