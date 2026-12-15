# Evidence dictionary and limits · v6.0

Use `library_manifest.json` as the machine-readable inventory. `schema_version` is the skill version. The [schema](../templates/manifest_6dim_schema.json) describes its core fields. Root `case.json` and `task.md` are controls with their own `control_sha256`. The six dimensions describe the remaining entries.

| Dimension | Interpretation |
|---|---|
| `1_file_types` | Extension counts and conflicting signatures. Check the bytes before deciding on repair. |
| `2_metadata_fields` | Per-path digest, size, extraction status, method, coverage and `fields`. Each field keeps value, source file, locator, method and review status. Omitted fields are unknown. |
| `3_directory_hierarchy` | Original directory paths, modes and memberships. A denied directory is a documented boundary. Do not infer its contents. |
| `4_duplicate_files` | SHA-256 equality supports byte identity. NFC and whitespace text agreement is only a review signal. |
| `5_version_diffs` | Named roles, evidence, candidate groups and directed comparisons. Only a ruling establishes the current target. |
| `6_permissions_and_provenance` | Effective reads, mode bits, symlinks, policy, exceptions and recovery. Inventory paths and digests themselves require authorized recipients. |

## Identity and adjudication

`D01` and similar IDs identify scan entries. `fields.doc_id` is an identifier printed in a source. `project_id`, DOI, date, instrument, authors, maintainer, operator, version and status keep separate meanings. Companion CSV/XLSX joins use exact paths, unambiguous basenames or a unique extracted document ID. Conflicting values are retained for review. A cited DOI or a date in a filename cannot establish ownership or publication history.

Start with the actual administrative bulletin. Check directional replacements, retractions, exact aliases and opposing rulings. Internal status is secondary. Matching stems and token similarity propose comparisons only. A comparison with `basis=candidate_comparison_only` has no established winner. Read both locations for units, signs, uncertainty and repeated parameters. Repeated labels are paired by occurrence, so reordering needs human review. Excerpts and numeric changes are bounded.

For a supported but missed administrative ruling, put a JSON array in `work/version_decisions.json` before scanning, e.g. `[{"canonical":"new.md","supersedes":["old.md"],"evidence":"admin.md[L1]"}]`. The exact authorized unit must identify both files and the decision. Check `WARN_VERSION_REVIEW`. An ungrounded or contradictory overlay is ignored. Record competing rulings as unresolved. Rerun with the same work directory for verification. If inputs or policies change, start a fresh run.

## Access, coverage and dependencies

Python 3.9+ on a POSIX filesystem, local files, single writer, no installation or network needed. Keep scripts together. Use a private work and output root with no overlapping directories or output links. Document paths and hashes may be disclosed only when the workorder permits. Protect the whole handover accordingly. Review any policy in prose before export. Explicit deny records, restricted companion rows and owner-only content are withheld from derived evidence across matching digests. Restricted tables may be withheld as a whole. This is conservative file-level filtering. Review field-level redactions, unparsed binaries, images, filenames and free text separately.

Text parsing covers UTF BOMs, UTF-8, GB18030 and a flagged Latin-1 fallback. Office uses ZIP/XML directly. Checks include paths, size, cell coordinates, slide order and missing coverage. No formula recalculation, interpretation of figures or guarantee of displayed spreadsheet formatting. Inputs above 50 MiB are streamed for hashes only. Archives are inventories only until deliberately unpacked. Locked, encrypted, malformed and empty files need an authorized replacement, OCR or a suitable reader.

PDF uses available host tools (`pdftotext`, PyMuPDF, pypdf or PyPDF2) and a limited simple-stream fallback. Page and time budgets can leave gaps. `pdftoppm` and Tesseract enable bounded OCR where installed. Check OCR visually, especially symbols and exponents. The optional preview tool uses LibreOffice or `rsvg-convert`. Review the actual PDF visually. An absent renderer means the preview is outstanding.

## Verification boundary

The JSON checker covers nested required properties, closed objects, types, item constraints, enums, bounds, local references and common schema combinations. It also recognizes flat maps, lists and named-field shorthand. Review warnings for unsupported keywords, prose, ambiguous dialects and self-contradictory requirements. Preserve the original case ID.

Verification reads the authored result, writes audit sidecars and seals the final files. Replay with `--input-dir` checks inventory, modes, control and source hashes, recorded copy/alias links and the complete sealed output file set. Omitting it limits replay to output evidence. The exported script pins the digest of `SHA256SUMS.txt` and access modes. The script and that ledger are excluded from their own checksum list. Keep a trusted copy of the script or its digest separately. This is an integrity check under trusted local execution, without signatures or protection against replacing the entire handover. Treat the cache as private trusted work. Rebuild in fresh roots for an independent extraction. Review natural-language obligations, semantic claims and release permissions separately.
